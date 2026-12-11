import asyncio
from copy import deepcopy

from persistence_scope import RecordKey, guild_profile_key
from progression_core import daily_claimed_today
from scoped_database import ScopedDatabaseManager, make_default_profile
from utils import normalize_profile_inventory


class MemoryBackend:
    def __init__(self):
        self.records = {}
        self.saved_batches = []

    async def load(self, key: RecordKey):
        value = self.records.get(key.cache_key)
        return deepcopy(value) if value is not None else None

    async def save_many(self, records, balance_events=()):
        batch = {key.cache_key: deepcopy(dict(value)) for key, value in records.items()}
        self.saved_batches.append(batch)
        self.records.update(batch)


def run(coro):
    return asyncio.run(coro)


def test_normalize_merges_legacy_list_into_existing_items():
    profile = {
        "items": {"clay pot": 2},
        "inventory": ["Schwag Seed", "clay pot", ""],
    }

    assert normalize_profile_inventory(profile) is True
    assert profile["items"] == {"clay pot": 3, "schwag seed": 1}
    assert "inventory" not in profile
    # Idempotent: a second pass changes nothing.
    assert normalize_profile_inventory(profile) is False


def test_normalize_creates_items_for_list_only_profiles():
    profile = {"inventory": ["schwag seed", "schwag seed"]}

    assert normalize_profile_inventory(profile) is True
    assert profile["items"] == {"schwag seed": 2}
    assert "inventory" not in profile


def test_manager_migrates_legacy_profile_once_at_load_and_persists_it():
    async def scenario():
        backend = MemoryBackend()
        key = guild_profile_key(100, 200)
        backend.records[key.cache_key] = {
            "grams": 90,
            "level": 1,
            "xp": 0,
            "inventory": ["schwag seed", "schwag seed"],
        }
        database = ScopedDatabaseManager(backend)

        profile = await database.get_profile(100, 200)
        assert profile["items"] == {"schwag seed": 2}
        assert "inventory" not in profile

        await database.flush()
        stored = backend.records[key.cache_key]
        assert stored["items"] == {"schwag seed": 2}
        assert "inventory" not in stored

    run(scenario())


def test_default_profile_has_no_legacy_keys():
    profile = make_default_profile()

    assert "inventory" not in profile
    assert "last_daily" not in profile
    assert profile["items"] == {}


def test_daily_claimed_today_uses_the_claim_date():
    from progression_core import _today

    assert daily_claimed_today({"last_daily_claim": _today()}) is True
    assert daily_claimed_today({"last_daily_claim": "2000-01-01"}) is False
    assert daily_claimed_today({}) is False
