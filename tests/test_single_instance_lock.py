"""Single-instance guarantee (audit B4/D12): the bot holds a session-level
Postgres advisory lock on a dedicated connection for its whole lifetime.
If the lock is already held, startup refuses to serve."""

import asyncio

import pytest

import persistence_bootstrap
from neon_scoped_backend import (
    SINGLE_INSTANCE_LOCK_KEY,
    NeonScopedBackend,
    SingleInstanceLockError,
)
from persistence_bootstrap import build_scoped_database


DSN = "postgresql://owner:password@ep-test.us-east-1.aws.neon.tech/idle_grow_op?sslmode=require"


def run(coro):
    return asyncio.run(coro)


class LockConnection:
    def __init__(self, *, granted: bool):
        self.granted = granted
        self.closed = False
        self.queries = []

    async def fetchval(self, sql, *params):
        self.queries.append((sql, params))
        if "pg_try_advisory_lock" in sql:
            return self.granted
        if "pg_advisory_unlock" in sql:
            return True
        raise AssertionError(sql)

    async def close(self):
        self.closed = True


def _backend(conn: LockConnection) -> NeonScopedBackend:
    async def connection_factory(**_kwargs):
        return conn

    return NeonScopedBackend(DSN, connection_factory=connection_factory)


def test_lock_acquired_and_held_until_close():
    conn = LockConnection(granted=True)
    backend = _backend(conn)

    async def scenario():
        await backend.acquire_single_instance_lock()
        assert backend._lock_conn is conn
        assert not conn.closed
        await backend.close()
        assert conn.closed
        assert backend._lock_conn is None

    run(scenario())
    sql, params = conn.queries[0]
    assert "pg_try_advisory_lock" in sql
    assert params == (SINGLE_INSTANCE_LOCK_KEY,)
    assert any("pg_advisory_unlock" in sql for sql, _ in conn.queries)


def test_lock_unavailable_raises_and_releases_connection():
    conn = LockConnection(granted=False)
    backend = _backend(conn)

    async def scenario():
        with pytest.raises(SingleInstanceLockError):
            await backend.acquire_single_instance_lock()
        assert backend._lock_conn is None

    run(scenario())
    assert conn.closed


def test_bootstrap_aborts_before_serving_when_lock_is_held(monkeypatch):
    state = {"closed": False, "verified": False}

    class LockedOutNeon:
        def __init__(self, _dsn):
            pass

        async def start(self):
            pass

        async def acquire_single_instance_lock(self):
            raise SingleInstanceLockError("held by another process")

        async def verify_schema(self):
            state["verified"] = True

        async def close(self):
            state["closed"] = True

    monkeypatch.setattr(persistence_bootstrap, "NeonScopedBackend", LockedOutNeon)

    with pytest.raises(SingleInstanceLockError):
        run(build_scoped_database(environ={
            "IDLE_PERSISTENCE_BACKEND": "neon",
            "IDLE_NEON_DATABASE_URL": DSN,
        }))
    # Startup aborted at the lock: schema was never touched and the
    # backend was closed behind it.
    assert state["verified"] is False
    assert state["closed"] is True
