"""Neon PostgreSQL implementation of Idle Grow's scoped persistence contract."""

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from persistence_contracts import (
    ATOMIC_SAVE_RPC,
    BALANCE_EVENT_COLUMNS,
    BALANCE_EVENTS_TABLE,
    CASINO_PROFIT_METRICS,
    NOTIFICATION_BATCH_RPC,
    REQUIRED_SCHEMA_VERSION,
    table_and_filters,
)
from persistence_scope import RecordKey
from persistence_store import BalanceEvent


logger = logging.getLogger(__name__)


class NeonSchemaError(RuntimeError):
    """The expected Idle Grow PostgreSQL schema is unavailable."""


class SingleInstanceLockError(RuntimeError):
    """Another live process already holds the single-instance lock."""


# Session-level Postgres advisory lock key ("IGRO" in ASCII hex). One fixed
# key for the whole game: whichever process holds it is the only live
# instance, and every other process must refuse to serve.
SINGLE_INSTANCE_LOCK_KEY = 0x4947524F


class NeonScopedBackend:
    """Bounded async connection pool for the Neon PostgreSQL database."""

    def __init__(self, dsn: str, *, pool_factory=None, connection_factory=None):
        address = urlsplit(str(dsn or ""))
        if (
            address.scheme not in {"postgres", "postgresql"}
            or not address.hostname
            or not address.hostname.endswith(".neon.tech")
        ):
            raise ValueError("IDLE_NEON_DATABASE_URL must be a Neon PostgreSQL URL")
        self._dsn = dsn
        self._pool_factory = pool_factory
        self._connection_factory = connection_factory
        self._pool = None
        self._lock_conn = None

    async def start(self) -> None:
        if self._pool is not None:
            raise RuntimeError("Neon pool is already started")
        factory = self._pool_factory
        if factory is None:
            import asyncpg

            factory = asyncpg.create_pool
        self._pool = await factory(
            dsn=self._dsn,
            min_size=0,
            max_size=3,
            timeout=15,
            command_timeout=20,
            max_inactive_connection_lifetime=45,
            server_settings={"application_name": "idle-grow-op"},
        )

    async def acquire_single_instance_lock(self) -> None:
        """Hold the game's single-instance advisory lock for this process.

        The lock is session-level, so it lives on a dedicated connection
        that is never pooled: the pool recycles connections after 45 idle
        seconds, which would silently drop the lock. This connection stays
        open for the process lifetime and is released only by close().
        """
        if self._lock_conn is not None:
            raise RuntimeError("single-instance lock is already held")
        factory = self._connection_factory
        if factory is None:
            import asyncpg

            factory = asyncpg.connect
        conn = await factory(
            dsn=self._dsn,
            timeout=15,
            server_settings={"application_name": "idle-grow-op-lock"},
        )
        try:
            acquired = await conn.fetchval(
                "SELECT pg_try_advisory_lock($1)", SINGLE_INSTANCE_LOCK_KEY
            )
        except Exception:
            await conn.close()
            raise
        if not acquired:
            await conn.close()
            logger.error(
                "Single-instance advisory lock is held by another live "
                "process — refusing to start a second instance"
            )
            raise SingleInstanceLockError(
                "single-instance advisory lock is held by another process"
            )
        self._lock_conn = conn
        logger.info(
            "Single-instance advisory lock acquired (key=%d) — this "
            "process is the only live instance",
            SINGLE_INSTANCE_LOCK_KEY,
        )

    async def close(self) -> None:
        lock_conn, self._lock_conn = self._lock_conn, None
        if lock_conn is not None:
            try:
                await lock_conn.fetchval(
                    "SELECT pg_advisory_unlock($1)", SINGLE_INSTANCE_LOCK_KEY
                )
            except Exception:
                # Closing the connection releases the session lock anyway.
                pass
            await lock_conn.close()
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()

    def _ready_pool(self):
        if self._pool is None:
            raise RuntimeError("Neon database is not started")
        return self._pool

    async def verify_schema(self) -> None:
        required_columns = {
            "global_accounts": {"user_id", "data"},
            "guild_profiles": {
                "guild_id", "user_id", "data", "balance", "heist_wins",
                "has_notification_work", "has_pending_notification_work",
                *CASINO_PROFIT_METRICS,
            },
            "guild_worlds": {"guild_id", "data"},
            BALANCE_EVENTS_TABLE: set(BALANCE_EVENT_COLUMNS),
        }
        async with self._ready_pool().acquire() as conn:
            version = await conn.fetchval(
                "SELECT 1 FROM public.app_schema_migrations WHERE version = $1",
                REQUIRED_SCHEMA_VERSION,
            )
            if version != 1:
                raise NeonSchemaError(
                    f"Missing Neon schema migration {REQUIRED_SCHEMA_VERSION}"
                )
            for table, expected in required_columns.items():
                rows = await conn.fetch(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=$1", table,
                )
                actual = {row["column_name"] for row in rows}
                if expected - actual:
                    raise NeonSchemaError(
                        f"Missing Neon columns in {table}: "
                        + ", ".join(sorted(expected - actual))
                    )
            for signature in (
                f"public.{ATOMIC_SAVE_RPC}(jsonb,jsonb,jsonb,jsonb)",
                f"public.{NOTIFICATION_BATCH_RPC}(bigint[])",
            ):
                if not await conn.fetchval(
                    "SELECT to_regprocedure($1::text)::text", signature,
                ):
                    raise NeonSchemaError(f"Missing Neon function {signature}")

    @staticmethod
    def _positive_int(value: Any, field: str) -> int:
        number = int(value)
        if number <= 0:
            raise ValueError(f"{field} must be positive")
        return number

    async def load(self, key: RecordKey) -> Mapping[str, Any] | None:
        table, filters = table_and_filters(key)
        where = " AND ".join(
            f"{column} = ${index}"
            for index, column in enumerate(filters, 1)
        )
        async with self._ready_pool().acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT data FROM public.{table} WHERE {where} LIMIT 1",
                *filters.values(),
            )
        if row is None:
            return None
        data = row["data"]
        return dict(json.loads(data) if isinstance(data, str) else data or {})

    async def load_all(self) -> dict[str, list[dict[str, Any]]]:
        """Every persisted record, for whole-database snapshot exports.

        Returns {table: [{key columns..., "data": {...}}]} with the same
        data parsing as load(). Read-only; used by data_export.
        """
        queries = {
            "global_accounts": "SELECT user_id, data FROM public.global_accounts",
            "guild_profiles": "SELECT guild_id, user_id, data FROM public.guild_profiles",
            "guild_worlds": "SELECT guild_id, data FROM public.guild_worlds",
        }
        snapshot: dict[str, list[dict[str, Any]]] = {}
        async with self._ready_pool().acquire() as conn:
            for table, query in queries.items():
                rows = await conn.fetch(query)
                records = []
                for row in rows:
                    record = {k: row[k] for k in row.keys() if k != "data"}
                    data = row["data"]
                    record["data"] = dict(
                        json.loads(data) if isinstance(data, str) else data or {}
                    )
                    records.append(record)
                snapshot[table] = records
        return snapshot

    async def save_many(
        self,
        records: Mapping[RecordKey, Mapping[str, Any]],
        balance_events: Sequence[BalanceEvent] = (),
    ) -> None:
        if not records and not balance_events:
            return
        payload = {
            "global_accounts": [], "guild_profiles": [], "guild_worlds": [],
        }
        for key, record in records.items():
            table, filters = table_and_filters(key)
            payload[table].append({**filters, "data": dict(record)})
        params = [
            json.dumps(payload[table], ensure_ascii=False, separators=(",", ":"))
            for table in ("global_accounts", "guild_profiles", "guild_worlds")
        ]
        params.append(
            json.dumps(
                [
                    {
                        "guild_id": event.guild_id,
                        "user_id": event.user_id,
                        "delta_grams": event.delta_grams,
                        "delta_cash": event.delta_cash,
                        "reason": event.reason,
                        "grams_after": event.grams_after,
                        "cash_after": event.cash_after,
                        "created_at": event.created_at.isoformat(),
                    }
                    for event in balance_events
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        # The 4-argument save function commits the record groups and the
        # balance events in one transaction: a profile write and its
        # ledger rows land together or not at all.
        async with self._ready_pool().acquire() as conn:
            await conn.fetchval(
                f"SELECT public.{ATOMIC_SAVE_RPC}"
                "($1::jsonb,$2::jsonb,$3::jsonb,$4::jsonb)",
                *params,
            )

    async def list_balance_events(
        self, guild_id: Any, user_id: Any, *, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Recent ledger rows for one player, newest first. Read-only."""
        guild_id = self._positive_int(guild_id, "guild_id")
        user_id = self._positive_int(user_id, "user_id")
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        async with self._ready_pool().acquire() as conn:
            rows = await conn.fetch(
                f"SELECT id,guild_id,user_id,delta_grams,delta_cash,reason,"
                f"grams_after,cash_after,created_at "
                f"FROM public.{BALANCE_EVENTS_TABLE} "
                "WHERE guild_id=$1 AND user_id=$2 ORDER BY id DESC LIMIT $3",
                guild_id, user_id, limit,
            )
        return [dict(row) for row in rows]

    async def _list_metric(
        self, guild_id: Any, metric: str, limit: int, *, clamp: bool = True,
    ) -> list[tuple[int, int]]:
        guild_id = self._positive_int(guild_id, "guild_id")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if metric not in {"balance", "heist_wins", *CASINO_PROFIT_METRICS}:
            raise ValueError("unsupported metric")
        # SQL identifier is selected from a fixed allowlist, never user input.
        sql = (
            f"SELECT user_id,{metric} FROM public.guild_profiles "
            f"WHERE guild_id=$1 ORDER BY {metric} DESC,user_id LIMIT $2"
        )
        async with self._ready_pool().acquire() as conn:
            rows = await conn.fetch(sql, guild_id, limit)
        return [
            (int(row["user_id"]), max(0, int(row[metric] or 0))
             if clamp else int(row[metric] or 0))
            for row in rows
        ]

    async def list_guild_leaderboard(
        self, guild_id: Any, *, limit: int = 10,
    ) -> list[tuple[int, int]]:
        return await self._list_metric(guild_id, "balance", limit)

    async def list_guild_heist_leaderboard(
        self, guild_id: Any, *, limit: int = 10,
    ) -> list[tuple[int, int]]:
        return await self._list_metric(guild_id, "heist_wins", limit)

    async def list_guild_casino_leaderboard(
        self, guild_id: Any, *, metric: str = "casino_total_profit",
        limit: int = 10,
    ) -> list[tuple[int, int]]:
        if metric not in CASINO_PROFIT_METRICS:
            raise ValueError("unsupported casino leaderboard metric")
        return await self._list_metric(guild_id, metric, limit, clamp=False)

    async def list_notification_candidates(
        self, guild_ids: list[Any] | tuple[Any, ...] | set[Any],
    ) -> list[tuple[int, int]]:
        ids = sorted({self._positive_int(x, "guild_id") for x in guild_ids})
        if not ids:
            return []
        async with self._ready_pool().acquire() as conn:
            rows = await conn.fetch(
                f"SELECT guild_id,user_id FROM public.{NOTIFICATION_BATCH_RPC}($1::bigint[])",
                ids,
            )
        return [(int(row["guild_id"]), int(row["user_id"])) for row in rows]
