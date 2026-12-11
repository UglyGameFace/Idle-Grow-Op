import asyncio
import time
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from persistence_scope import GUILD_PROFILE_PREFIX, RecordKey, parse_cache_key


# Reason recorded on a ledger row when the mutation that changed the
# balance did not annotate one (see ScopedRecordStore.note_balance_reason).
DEFAULT_BALANCE_REASON = "balance_change"


@dataclass(frozen=True, slots=True)
class BalanceEvent:
    """One append-only ledger row for a profile balance change.

    Emitted by the store's flush path (never by action call sites) when a
    flushed profile's wallet (``grams``) or ``dirty_cash`` differs from
    the last persisted values, and written by the backend in the same
    atomic batch as the profile itself.
    """

    guild_id: int
    user_id: int
    delta_grams: int
    delta_cash: int
    reason: str
    grams_after: int
    cash_after: int
    created_at: datetime


def _money_pair(record: Mapping[str, Any]) -> tuple[int, int]:
    """The (grams, dirty_cash) balance pair of a profile record."""

    def _as_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    return _as_int(record.get("grams")), _as_int(record.get("dirty_cash"))


class RecordBackend(Protocol):
    async def load(self, key: RecordKey) -> Mapping[str, Any] | None:
        """Load one scoped record, returning None when it does not exist."""

    async def save_many(
        self,
        records: Mapping[RecordKey, Mapping[str, Any]],
        balance_events: Sequence[BalanceEvent] = (),
    ) -> None:
        """Persist exactly the supplied records atomically from the store's perspective.

        ``balance_events`` ride in the same atomic batch: either the
        records and their ledger rows all persist, or none of them do.
        """


DefaultFactory = Callable[[RecordKey], MutableMapping[str, Any]]


@dataclass(frozen=True, slots=True)
class FlushResult:
    saved_keys: tuple[str, ...]
    balance_events: tuple[BalanceEvent, ...] = field(default_factory=tuple)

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
        # Last persisted (grams, dirty_cash) per profile cache key. The
        # flush path diffs against this baseline to derive ledger rows;
        # it advances only after a save succeeds, so a failed flush
        # re-derives the same events on retry instead of duplicating or
        # losing them.
        self._persisted_money: dict[str, tuple[int, int]] = {}
        # Optional per-profile reason for the next balance change,
        # consumed by the flush that persists that change.
        self._pending_reasons: dict[str, str] = {}

    @property
    def cached_keys(self) -> frozenset[str]:
        return frozenset(self._cache)

    def live_lock_owners(self) -> tuple[frozenset[int], frozenset[int]]:
        """(scope ids, user ids) referenced by at least one cached record.

        Used to prune per-scope/per-account lock registries: a lock is
        only prunable once no cached record references its owner.
        """
        scopes: set[int] = set()
        users: set[int] = set()
        for cache_key in self._cache:
            try:
                key = parse_cache_key(cache_key)
            except ValueError:
                continue
            if key.guild_id is not None:
                scopes.add(int(key.guild_id))
            if key.user_id is not None:
                users.add(int(key.user_id))
        return frozenset(scopes), frozenset(users)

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
            if key.kind == GUILD_PROFILE_PREFIX:
                # The persisted baseline is what the record was loaded
                # with — or, for a brand-new profile, its starting
                # balances, so creation itself is not a ledger event.
                self._persisted_money[cache_key] = _money_pair(record)
            if loaded is None:
                self._mark_cache_key_dirty(cache_key)
            return record

    def note_balance_reason(self, key: RecordKey, reason: str) -> None:
        """Annotate the reason for a profile's next balance change.

        Optional: mutations that know why a balance is about to change
        may note it; the flush that persists the change consumes the
        note. Unannotated changes are recorded with
        ``DEFAULT_BALANCE_REASON``.
        """
        if key.kind != GUILD_PROFILE_PREFIX:
            raise ValueError("balance reasons apply to guild profiles only")
        text = str(reason or "").strip()
        if not text:
            raise ValueError("balance reason must not be empty")
        self._pending_reasons[key.cache_key] = text

    def _mark_cache_key_dirty(self, cache_key: str) -> None:
        self._versions[cache_key] = self._versions.get(cache_key, 0) + 1
        self._dirty.add(cache_key)

    def mark_dirty(self, key: RecordKey) -> None:
        cache_key = key.cache_key
        if cache_key not in self._cache:
            raise KeyError(f"cannot mark uncached record dirty: {cache_key}")
        self._mark_cache_key_dirty(cache_key)

    def _forget(self, cache_key: str) -> None:
        self._cache.pop(cache_key, None)
        self._versions.pop(cache_key, None)
        self._load_locks.pop(cache_key, None)
        self._last_access.pop(cache_key, None)
        self._persisted_money.pop(cache_key, None)
        self._pending_reasons.pop(cache_key, None)

    def evict(self, key: RecordKey) -> None:
        cache_key = key.cache_key
        if cache_key in self._dirty:
            raise RuntimeError(f"cannot evict dirty record: {cache_key}")
        self._forget(cache_key)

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
            self._forget(cache_key)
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

            events: list[BalanceEvent] = []
            flushed_money: dict[str, tuple[int, int]] = {}
            now = datetime.now(timezone.utc)
            for key, record in records.items():
                if key.kind != GUILD_PROFILE_PREFIX:
                    continue
                current = _money_pair(record)
                flushed_money[key.cache_key] = current
                baseline = self._persisted_money.get(key.cache_key)
                if baseline is None or baseline == current:
                    continue
                events.append(
                    BalanceEvent(
                        guild_id=int(key.guild_id),
                        user_id=int(key.user_id),
                        delta_grams=current[0] - baseline[0],
                        delta_cash=current[1] - baseline[1],
                        reason=self._pending_reasons.get(
                            key.cache_key, DEFAULT_BALANCE_REASON
                        ),
                        grams_after=current[0],
                        cash_after=current[1],
                        created_at=now,
                    )
                )

            await self._backend.save_many(records, events)

            # The save succeeded: advance the persisted baselines to the
            # flushed snapshot and drop any consumed reason notes. On a
            # failed save neither happens, so the retry re-derives the
            # same events and no orphan ledger rows can exist.
            for cache_key, money in flushed_money.items():
                self._persisted_money[cache_key] = money
                self._pending_reasons.pop(cache_key, None)

            for cache_key in snapshot_keys:
                if self._versions.get(cache_key, 0) == snapshot_versions[cache_key]:
                    self._dirty.discard(cache_key)
            return FlushResult(
                saved_keys=snapshot_keys,
                balance_events=tuple(events),
            )
