import asyncio
from copy import deepcopy

from persistence_scope import RecordKey, guild_profile_key
from persistence_store import ScopedRecordStore
from scoped_database import ScopedDatabaseManager, default_record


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


def test_scope_locks_are_per_scope_and_accounts_are_separate():
    async def scenario():
        database = ScopedDatabaseManager(MemoryBackend())

        assert database.scope_lock(123) is database.scope_lock(123)
        assert database.scope_lock(123) is not database.scope_lock(456)
        assert database.account_lock(42) is database.account_lock(42)
        assert not hasattr(database, "lock")

        # Two different scopes can hold their locks at the same time.
        async with database.scope_lock(1):
            async with database.scope_lock(2):
                pass

        # The same scope serializes.
        order = []

        async def worker(name, delay):
            async with database.scope_lock(7):
                order.append(("enter", name))
                await asyncio.sleep(delay)
                order.append(("exit", name))

        await asyncio.gather(worker("a", 0.05), worker("b", 0.0))
        assert order == [("enter", "a"), ("exit", "a"), ("enter", "b"), ("exit", "b")]

        # locked_scopes holds several scopes at once.
        async with database.locked_scopes(9, 3, 9):
            assert database.scope_lock(3).locked()
            assert database.scope_lock(9).locked()
        assert not database.scope_lock(3).locked()

    run(scenario())


def test_evict_idle_drops_clean_idle_records_and_reloads_them():
    async def scenario():
        backend = MemoryBackend()
        store = ScopedRecordStore(backend, default_record)
        key_a = guild_profile_key(100, 100000000000000001)
        key_b = guild_profile_key(100, 100000000000000002)
        await store.get(key_a)
        await store.get(key_b)
        await store.flush()
        assert store.dirty_keys == frozenset()

        evicted = store.evict_idle(now=10_000.0, max_idle_seconds=900.0, max_records=1000)
        assert set(evicted) == {key_a.cache_key, key_b.cache_key}
        assert store.cached_keys == frozenset()

        # After eviction the record reloads from the backend copy.
        reloaded = await store.get(key_a)
        assert reloaded["grams"] == 500

    run(scenario())


def test_evict_idle_never_drops_dirty_records_and_respects_the_size_cap():
    async def scenario():
        backend = MemoryBackend()
        store = ScopedRecordStore(backend, default_record)
        keys = [guild_profile_key(100, 100000000000000001 + user) for user in range(5)]
        for key in keys:
            await store.get(key)
        await store.flush()

        # One record becomes dirty; with nothing idle-expired, the size
        # cap forces out the coldest clean records but the dirty one
        # survives regardless.
        import time as _time

        store.mark_dirty(keys[0])
        evicted = store.evict_idle(
            now=_time.monotonic(), max_idle_seconds=900.0, max_records=3
        )
        assert keys[0].cache_key not in evicted
        assert keys[0].cache_key in store.cached_keys
        assert len(store.cached_keys) == 3
        assert len(evicted) == 2

        # Nothing is idle and the cache is within the cap: no evictions.
        fresh = ScopedRecordStore(backend, default_record)
        key = guild_profile_key(200, 100000000000000001)
        await fresh.get(key)
        await fresh.flush()
        import time as _time

        assert fresh.evict_idle(
            now=_time.monotonic(), max_idle_seconds=900.0, max_records=1000
        ) == ()

    run(scenario())
