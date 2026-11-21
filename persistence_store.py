import asyncio
import time
from collections.abc import Callable, Mapping, MutableMapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol

from persistence_scope import RecordKey, parse_cache_key


class RecordBackend(Protocol):
    async def load(self, key: RecordKey) -> Mapping[str, Any] | None:
        """Load one scoped record, returning None when it does not exist."""

    async def save_many(self, records: Mapping[RecordKey, Mapping[str, Any]]) -> None:
        """Persist exactly the supplied records atomically from the store's perspective."""


DefaultFactory = Callable[[RecordKey], MutableMapping[str, Any]]


@dataclass(frozen=True, slots=True)
class FlushResult:
    saved_keys: tuple[str, ...]

    @property
    def saved_count(self) -> int:
        return len(self.saved_keys)


class ScopedRecordStore:
    """Lazy in-memory cache for explicitly scoped persistence records.

    Records are loaded one at a time. Only keys explicitly marked dirty are
    written. Failed writes stay dirty so the next flush can retry them.
    """

    def __init__(self, backend: RecordBackend, default_factory: DefaultFactory):
        self._backend = backend
        self._default_factory = default_factory
        self._cache: dict[str, MutableMapping[str, Any]] = {}
        self._dirty: set[str] = set()
        self._versions: dict[str, int] = {}
        self._load_locks: dict[str, asyncio.Lock] = {}
        self._last_access: dict[str, float] = {}
        self._flush_lock = asyncio.Lock()

    @property
    def cached_keys(self) -> frozenset[str]:
        return frozenset(self._cache)

    @property
    def dirty_keys(self) -> frozenset[str]:
        return frozenset(self._dirty)

    def is_cached(self, key: RecordKey) -> bool:
        return key.cache_key in self._cache

    def peek_cached(
        self,
        key: RecordKey,
    ) -> MutableMapping[str, Any] | None:
        return self._cache.get(key.cache_key)

    async def get(self, key: RecordKey) -> MutableMapping[str, Any]:
        cache_key = key.cache_key
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._last_access[cache_key] = time.monotonic()
            return cached

        load_lock = self._load_locks.setdefault(cache_key, asyncio.Lock())
        async with load_lock:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._last_access[cache_key] = time.monotonic()
                return cached

            loaded = await self._backend.load(key)
            if loaded is None:
                record = deepcopy(self._default_factory(key))
            else:
                record = deepcopy(dict(loaded))

            self._cache[cache_key] = record
            self._last_access[cache_key] = time.monotonic()
            self._versions.setdefault(cache_key, 0)
            if loaded is None:
                self._mark_cache_key_dirty(cache_key)
            return record

    def _mark_cache_key_dirty(self, cache_key: str) -> None:
        self._versions[cache_key] = self._versions.get(cache_key, 0) + 1
        self._dirty.add(cache_key)

    def mark_dirty(self, key: RecordKey) -> None:
        cache_key = key.cache_key
        if cache_key not in self._cache:
            raise KeyError(f"cannot mark uncached record dirty: {cache_key}")
        self._mark_cache_key_dirty(cache_key)

    def evict(self, key: RecordKey) -> None:
        cache_key = key.cache_key
        if cache_key in self._dirty:
            raise RuntimeError(f"cannot evict dirty record: {cache_key}")
        self._cache.pop(cache_key, None)
        self._versions.pop(cache_key, None)
        self._load_locks.pop(cache_key, None)
        self._last_access.pop(cache_key, None)

    def evict_idle(
        self,
        *,
        now: float,
        max_idle_seconds: float,
        max_records: int,
    ) -> tuple[str, ...]:
        """Evict clean records past the idle TTL or beyond the size cap.

        Dirty records are never evicted. Idle eviction runs first; if the
        cache is still above ``max_records``, the coldest clean records
        go next. Returns the evicted cache keys, coldest first.
        """

        clean = sorted(
            (key for key in self._cache if key not in self._dirty),
            key=lambda key: self._last_access.get(key, 0.0),
        )
        evicted: list[str] = []
        remaining = len(self._cache)
        for cache_key in clean:
            idle_for = now - self._last_access.get(cache_key, 0.0)
            if idle_for <= max_idle_seconds and remaining <= max_records:
                break
            self._cache.pop(cache_key, None)
            self._versions.pop(cache_key, None)
            self._load_locks.pop(cache_key, None)
            self._last_access.pop(cache_key, None)
            evicted.append(cache_key)
            remaining -= 1
        return tuple(evicted)

    async def flush(self) -> FlushResult:
        async with self._flush_lock:
            snapshot_keys = tuple(sorted(self._dirty))
            if not snapshot_keys:
                return FlushResult(saved_keys=())

            snapshot_versions = {
                cache_key: self._versions.get(cache_key, 0)
                for cache_key in snapshot_keys
            }
            records: dict[RecordKey, Mapping[str, Any]] = {}
            for cache_key in snapshot_keys:
                record = self._cache.get(cache_key)
                if record is None:
                    raise RuntimeError(f"dirty record missing from cache: {cache_key}")
                records[parse_cache_key(cache_key)] = deepcopy(dict(record))

            await self._backend.save_many(records)

            for cache_key in snapshot_keys:
                if self._versions.get(cache_key, 0) == snapshot_versions[cache_key]:
                    self._dirty.discard(cache_key)
            return FlushResult(saved_keys=snapshot_keys)
