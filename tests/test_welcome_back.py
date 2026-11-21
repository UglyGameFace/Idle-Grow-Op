import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

from game_hub import GameHub, _format_away, _welcome_back_summary
from progression_core import _today
from scoped_database import make_default_profile
from world_modes import GameScope, MODE_SERVER, POLICY_SERVER


NOW = 1_800_000_000.0


def test_format_away():
    assert _format_away(45 * 60) == "45m"
    assert _format_away(3 * 3600 + 20 * 60) == "3h 20m"
    assert _format_away(2 * 86400 + 4 * 3600) == "2d 4h"


def test_summary_counts_ready_work_and_daily():
    profile = make_default_profile()
    profile["plants"] = [
        {"strain": "schwag", "ready_at": NOW - 10},
        {"strain": "schwag", "ready_at": NOW - 5},
        {"strain": "og kush", "ready_at": NOW + 3600},
    ]
    profile["processing_queue"] = [
        {"type": "wax", "finish_time": NOW - 60},
        {"type": "rosin", "finish_time": NOW + 600},
    ]

    summary = _welcome_back_summary(profile, {}, now=NOW, away_seconds=3 * 3600)

    assert "3h 0m" in summary
    assert "**2 plant(s)**" in summary
    assert "**1 lab batch(es)**" in summary
    assert "daily reward" in summary


def test_summary_is_none_when_nothing_finished_and_daily_claimed():
    profile = make_default_profile()
    profile["last_daily_claim"] = _today()
    profile["plants"] = [{"strain": "schwag", "ready_at": NOW + 3600}]

    assert _welcome_back_summary(profile, {}, now=NOW, away_seconds=7200) is None


class MemoryDatabase:
    def __init__(self, profile):
        self.profile = profile
        self.dirty = []
        self.lock = asyncio.Lock()

    def scope_lock(self, scope_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    async def get_profile(self, scope_id, user_id):
        return self.profile

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.append((scope_id, user_id))


def test_welcome_back_stamps_login_and_only_summarizes_after_an_hour():
    async def scenario():
        profile = make_default_profile()
        profile["last_login"] = time.time() - 3 * 3600
        profile["plants"] = [{"strain": "schwag", "ready_at": time.time() - 10}]
        database = MemoryDatabase(profile)
        cog = GameHub(SimpleNamespace(db=database))
        scope = GameScope(
            guild_id=123,
            user_id=42,
            policy=POLICY_SERVER,
            mode=MODE_SERVER,
            scope_id=123,
            selection_explicit=True,
        )

        summary = await cog._welcome_back(scope, profile, {}, 42)
        assert summary is not None and "plant" in summary
        assert profile["last_login"] > time.time() - 60
        assert database.dirty == [(123, 42)]

        # An immediate reopen is not a welcome-back moment.
        database.dirty.clear()
        assert await cog._welcome_back(scope, profile, {}, 42) is None

        # A brand-new profile (no recorded login) just gets stamped.
        fresh = make_default_profile()
        database.profile = fresh
        assert await cog._welcome_back(scope, fresh, {}, 42) is None
        assert fresh["last_login"] > 0

    asyncio.run(scenario())


def test_summary_notes_a_hot_strain_but_market_alone_is_not_a_summary():
    profile = make_default_profile()
    profile["last_daily_claim"] = _today()
    profile["plants"] = [{"strain": "schwag", "ready_at": NOW - 5}]
    world = {"strain_prices": {"gelato": 1.62, "schwag": 0.95}}

    summary = _welcome_back_summary(profile, world, now=NOW, away_seconds=3 * 3600)
    assert "Gelato #33" in summary
    assert "162%" in summary
    assert "/market" in summary

    # Nothing finished and the daily is claimed: a hot market on its own
    # does not manufacture a welcome-back panel.
    profile["plants"] = []
    assert _welcome_back_summary(profile, world, now=NOW, away_seconds=3 * 3600) is None
