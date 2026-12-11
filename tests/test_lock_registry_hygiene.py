import asyncio
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest

from game_hub import GameHub
from panel_actions import ActionOnCooldown, CooldownGuard, CooldownSpec
from persistence_scope import RecordKey, guild_profile_key
from scoped_database import ScopedDatabaseManager


class MemoryBackend:
    def __init__(self):
        self.records = {}

    async def load(self, key: RecordKey):
        value = self.records.get(key.cache_key)
        return deepcopy(value) if value is not None else None

    async def save_many(self, records, balance_events=()):
        for key, value in records.items():
            self.records[key.cache_key] = deepcopy(dict(value))


def run(coro):
    return asyncio.run(coro)


def test_manager_locks_are_pruned_with_their_cache_records():
    async def scenario():
        database = ScopedDatabaseManager(MemoryBackend())
        await database.get_profile(100, 200)
        await database.flush()

        live_scope = database.scope_lock(100)
        dead_scope = database.scope_lock(999)
        live_account = database.account_lock(200)
        dead_account = database.account_lock(777)
        assert database._scope_locks[999] is dead_scope

        pruned = database.prune_idle_locks()

        assert pruned == (1, 1)
        assert database._scope_locks == {100: live_scope}
        assert database._account_locks == {200: live_account}

        # Once the last record for the scope leaves the cache, its lock
        # is pruned too.
        database.store.evict(guild_profile_key(100, 200))
        pruned = database.prune_idle_locks()
        assert pruned == (1, 1)
        assert database._scope_locks == {}
        assert database._account_locks == {}

    run(scenario())


def test_held_manager_lock_is_never_pruned():
    async def scenario():
        database = ScopedDatabaseManager(MemoryBackend())
        lock = database.scope_lock(555)
        await lock.acquire()
        try:
            assert database.prune_idle_locks() == (0, 0)
            assert database._scope_locks[555] is lock
        finally:
            lock.release()
        assert database.prune_idle_locks() == (1, 0)
        assert database._scope_locks == {}

    run(scenario())


def test_panel_lock_sweep_drops_idle_and_keeps_recent_and_held():
    async def scenario():
        cog = GameHub(SimpleNamespace())
        now = time.monotonic()
        idle_lock = cog.panel_lock(100, 200)
        recent_lock = cog.panel_lock(100, 201)
        held_lock = cog.panel_lock(100, 202)
        await held_lock.acquire()
        try:
            cog._panel_lock_seen[(100, 200)] = now - 1000.0
            cog._panel_lock_seen[(100, 201)] = now + 1000.0
            cog._panel_lock_seen[(100, 202)] = now - 1000.0

            evicted = cog.sweep_idle_panel_locks(now=now + 100.0)

            assert evicted == ((100, 200),)
            assert cog._panel_locks[(100, 201)] is recent_lock
            assert cog._panel_locks[(100, 202)] is held_lock
            assert (100, 200) not in cog._panel_lock_seen

            # An evicted lock is recreated on demand.
            assert cog.panel_lock(100, 200) is not idle_lock
        finally:
            held_lock.release()

    run(scenario())


def test_cooldown_guard_sweeps_expired_windows_on_acquire():
    clock = {"now": 1000.0}
    guard = CooldownGuard(clock=lambda: clock["now"])
    spec_a = CooldownSpec(1, 10)
    spec_b = CooldownSpec(1, 60)

    guard.acquire("a", spec_a, user_id=1, guild_id=1, channel_id=1)
    with pytest.raises(ActionOnCooldown):
        guard.acquire("a", spec_a, user_id=1, guild_id=1, channel_id=1)
    assert len(guard._windows) == 1

    # After A's window expires, an unrelated acquire sweeps it.
    clock["now"] += 11.0
    guard.acquire("b", spec_b, user_id=1, guild_id=1, channel_id=1)
    assert len(guard._windows) == 1
    assert next(iter(guard._windows))[0] == "b"

    # A starts a fresh window rather than staying exhausted.
    guard.acquire("a", spec_a, user_id=1, guild_id=1, channel_id=1)
    with pytest.raises(ActionOnCooldown):
        guard.acquire("a", spec_a, user_id=1, guild_id=1, channel_id=1)
