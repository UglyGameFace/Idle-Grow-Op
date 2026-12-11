import asyncio
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from persistence_scope import RecordKey, guild_profile_key
from persistence_store import DEFAULT_BALANCE_REASON, ScopedRecordStore
from scoped_database import ScopedDatabaseManager


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "005_balance_ledger.sql"


class LedgerBackend:
    """In-memory backend that persists ledger rows with the record batch.

    Events are only recorded when the save succeeds, mirroring the Neon
    backend's single-transaction behaviour.
    """

    def __init__(self, records=None):
        self.records = {
            key.cache_key: deepcopy(value)
            for key, value in (records or {}).items()
        }
        self.events = []
        self.fail_saves = False

    async def load(self, key: RecordKey) -> Mapping[str, Any] | None:
        value = self.records.get(key.cache_key)
        return deepcopy(value) if value is not None else None

    async def save_many(self, records, balance_events=()):
        if self.fail_saves:
            raise RuntimeError("backend unavailable")
        batch = {key.cache_key: deepcopy(dict(value)) for key, value in records.items()}
        self.records.update(batch)
        self.events.extend(balance_events)

    async def list_balance_events(self, guild_id, user_id, *, limit=50):
        rows = [
            event for event in self.events
            if event.guild_id == int(guild_id) and event.user_id == int(user_id)
        ]
        return list(reversed(rows))[:limit]


def defaults(key):
    if key.kind == "profile":
        return {"grams": 500, "dirty_cash": 0, "plants": []}
    return {"weather": "Sunny"}


def run(coro):
    return asyncio.run(coro)


def test_credit_produces_exactly_one_ledger_row():
    async def scenario():
        key = guild_profile_key(100, 200)
        backend = LedgerBackend({key: {"grams": 500, "dirty_cash": 10}})
        store = ScopedRecordStore(backend, defaults)
        profile = await store.get(key)
        profile["grams"] = 750
        store.mark_dirty(key)

        result = await store.flush()

        assert len(result.balance_events) == 1
        (event,) = backend.events
        assert event.guild_id == 100
        assert event.user_id == 200
        assert event.delta_grams == 250
        assert event.delta_cash == 0
        assert event.grams_after == 750
        assert event.cash_after == 10
        assert event.reason == DEFAULT_BALANCE_REASON
        assert event.created_at is not None

    run(scenario())


def test_debit_with_noted_reason_and_both_currencies():
    async def scenario():
        key = guild_profile_key(100, 200)
        backend = LedgerBackend({key: {"grams": 750, "dirty_cash": 10}})
        store = ScopedRecordStore(backend, defaults)
        profile = await store.get(key)
        store.note_balance_reason(key, "shop_purchase")
        profile["grams"] = 700
        profile["dirty_cash"] = 25
        store.mark_dirty(key)

        await store.flush()

        (event,) = backend.events
        assert event.delta_grams == -50
        assert event.delta_cash == 15
        assert event.grams_after == 700
        assert event.cash_after == 25
        assert event.reason == "shop_purchase"

    run(scenario())


def test_failed_flush_leaves_no_orphan_and_retry_emits_once():
    async def scenario():
        key = guild_profile_key(100, 200)
        backend = LedgerBackend({key: {"grams": 500, "dirty_cash": 0}})
        store = ScopedRecordStore(backend, defaults)
        profile = await store.get(key)
        profile["grams"] = 900
        store.mark_dirty(key)
        backend.fail_saves = True

        with pytest.raises(RuntimeError, match="backend unavailable"):
            await store.flush()

        assert backend.events == []
        assert backend.records[key.cache_key]["grams"] == 500

        backend.fail_saves = False
        await store.flush()

        assert len(backend.events) == 1
        assert backend.events[0].delta_grams == 400
        assert backend.events[0].grams_after == 900

    run(scenario())


def test_non_money_save_produces_no_ledger_row():
    async def scenario():
        key = guild_profile_key(100, 200)
        backend = LedgerBackend(
            {key: {"grams": 500, "dirty_cash": 3, "heat": 0}}
        )
        store = ScopedRecordStore(backend, defaults)
        profile = await store.get(key)
        profile["heat"] = 5
        store.mark_dirty(key)

        result = await store.flush()

        assert result.saved_keys == (key.cache_key,)
        assert result.balance_events == ()
        assert backend.events == []

    run(scenario())


def test_new_profile_creation_is_not_a_ledger_event():
    async def scenario():
        key = guild_profile_key(100, 200)
        backend = LedgerBackend()
        store = ScopedRecordStore(backend, defaults)

        await store.get(key)
        result = await store.flush()

        assert result.saved_keys == (key.cache_key,)
        assert backend.events == []

    run(scenario())


def test_baseline_advances_so_unchanged_money_stays_quiet():
    async def scenario():
        key = guild_profile_key(100, 200)
        backend = LedgerBackend({key: {"grams": 500, "dirty_cash": 0}})
        store = ScopedRecordStore(backend, defaults)
        profile = await store.get(key)
        profile["grams"] = 600
        store.mark_dirty(key)
        await store.flush()
        profile["heat"] = 1
        store.mark_dirty(key)
        await store.flush()

        assert len(backend.events) == 1
        assert backend.events[0].delta_grams == 100

    run(scenario())


def test_manager_passthroughs_note_reason_and_read_events():
    async def scenario():
        backend = LedgerBackend(
            {guild_profile_key(100, 200): {"grams": 500, "dirty_cash": 0}}
        )
        manager = ScopedDatabaseManager(backend)
        profile = await manager.get_profile(100, 200)
        manager.note_profile_balance_reason(100, 200, "daily_claim")
        profile["grams"] = 650
        manager.mark_profile_dirty(100, 200)
        await manager.flush()

        events = await manager.list_recent_balance_events(100, 200)
        assert len(events) == 1
        assert events[0].delta_grams == 150
        assert events[0].reason == "daily_claim"

    run(scenario())


def test_balance_ledger_migration_matches_backend_contract():
    source = MIGRATION.read_text(encoding="utf-8")

    assert "create table if not exists public.balance_events" in source
    for column in (
        "delta_grams", "delta_cash", "reason", "grams_after",
        "cash_after", "created_at",
    ):
        assert column in source
    assert "idle_grow_save_scoped_records(" in source
    assert "p_balance_events jsonb" in source
    assert "insert into public.balance_events" in source
    assert "from public, anon, authenticated" in source
    assert "to service_role" in source
    assert "values ('005_balance_ledger')" in source
    assert source.lstrip().startswith("begin;")
    assert source.rstrip().endswith("commit;")
