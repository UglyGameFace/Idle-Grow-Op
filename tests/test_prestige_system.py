import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import discord

from casino_contracts import CASINO_ESCROW_KEY, make_blackjack_escrow
from game_hub import HUB_SINGLE_FLIGHT_ACTIONS, SAFE_HUB_COMMANDS
from progression import Progression, _prestige_refusal
from progression_core import (
    PRESTIGE_REQUIRED_LEVEL,
    prestige_eligible,
    prestige_level,
    prestige_multiplier,
)
from scoped_database import make_default_profile, prestige_gameplay_profile
from world_modes import GameScope, MODE_SERVER, POLICY_SERVER


def run(coro):
    return asyncio.run(coro)


def test_prestige_multiplier_and_eligibility():
    profile = make_default_profile()
    assert prestige_level(profile) == 0
    assert prestige_multiplier(profile) == 1.0
    assert not prestige_eligible(profile)

    profile["prestige"] = 3
    assert prestige_multiplier(profile) == 1.15

    profile["level"] = PRESTIGE_REQUIRED_LEVEL - 1
    assert not prestige_eligible(profile)
    profile["level"] = PRESTIGE_REQUIRED_LEVEL
    assert prestige_eligible(profile)


def test_prestige_reset_keeps_lifetime_progress_and_bumps_level():
    profile = make_default_profile()
    profile.update(
        {
            "grams": 999_999,
            "level": 50,
            "xp": 123_456,
            "prestige": 2,
            "plants": [{"strain": "schwag"}],
            "items": {"smart pot": 4},
            "achievements": ["first_harvest"],
            "stats": {"total_earned": 5_000_000},
            "crew_id": "crew-1",
            "created_at": 111,
            "daily_streak": 6,
            "last_daily_claim": "2026-11-20",
            "settings": {"notifications": False},
        }
    )

    prestige_gameplay_profile(profile)

    assert profile["prestige"] == 3
    assert profile["level"] == 1
    assert profile["xp"] == 0
    assert profile["grams"] == 500
    assert profile["plants"] == []
    assert profile["items"] == {}
    # Lifetime progress survives the reset.
    assert profile["achievements"] == ["first_harvest"]
    assert profile["stats"] == {"total_earned": 5_000_000}
    assert profile["crew_id"] == "crew-1"
    assert profile["created_at"] == 111
    assert profile["daily_streak"] == 6
    # Today's claim survives so prestige can't be used to claim twice.
    assert profile["last_daily_claim"] == "2026-11-20"
    assert profile["settings"] == {"notifications": False}


def test_prestige_refusals():
    profile = make_default_profile()
    assert "level" in _prestige_refusal(profile)

    profile["level"] = PRESTIGE_REQUIRED_LEVEL
    assert _prestige_refusal(profile) is None

    import time

    profile["jail_until"] = time.time() + 600
    assert "jailed" in _prestige_refusal(profile)
    profile["jail_until"] = 0

    profile[CASINO_ESCROW_KEY] = make_blackjack_escrow(500, now=time.time())
    assert "blackjack" in _prestige_refusal(profile)


class MemoryDatabase:
    def __init__(self, profile):
        self.profile = profile
        self.dirty = []
        self.lock = asyncio.Lock()

    def scope_lock(self, scope_id):
        return self.lock

    def account_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    async def get_profile(self, scope_id, user_id):
        return self.profile

    async def get_world(self, guild_id):
        return {"world_mode_config": {}}

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.append((scope_id, user_id))


class FakeResponse:
    def __init__(self):
        self.edits = []
        self.deferred = False

    async def defer(self, **kwargs):
        self.deferred = True

    async def edit_message(self, **kwargs):
        self.edits.append(kwargs)


def eligible_profile():
    profile = make_default_profile()
    profile.update({"level": PRESTIGE_REQUIRED_LEVEL, "grams": 250_000, "prestige": 1})
    return profile


def test_prestige_command_and_confirm_flow():
    async def scenario():
        profile = eligible_profile()
        database = MemoryDatabase(profile)
        cog = Progression(SimpleNamespace(db=database))
        scope = GameScope(guild_id=123, user_id=42, policy=POLICY_SERVER, mode=MODE_SERVER, scope_id=123, selection_explicit=True)
        cog._profile = lambda ctx: _async_value((scope, profile))

        sent = []

        class Ctx:
            author = SimpleNamespace(id=42, display_name="Grower")
            guild = SimpleNamespace(id=123)

            async def send(self, **kwargs):
                sent.append(kwargs)
                return SimpleNamespace(id=999)

        await Progression.prestige(cog, Ctx())
        assert len(sent) == 1
        view = sent[0]["view"]
        assert isinstance(view.children[0], discord.ui.Button)

        response = FakeResponse()

        async def edit_original_response(**kwargs):
            response.edits.append(kwargs)

        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42),
            response=response,
            edit_original_response=edit_original_response,
        )
        await cog._apply_prestige(interaction, view)
        assert response.deferred is True

        assert profile["prestige"] == 2
        # The fresh save starts at level 1 with $500, then the ⭐ Reborn
        # check pays its reward in: first_prestige unlocks for $25,000
        # plus a 5,000 XP head start (prestige-scaled curve → level 7).
        assert profile["level"] == 7
        assert profile["grams"] == 500 + 25_000
        assert "first_prestige" in profile["achievements"]
        assert database.dirty == [(123, 42)]
        edit = response.edits[-1]
        assert "Prestige 2" in edit["embed"].description

    run(scenario())


def test_prestige_command_refuses_below_required_level():
    async def scenario():
        profile = make_default_profile()
        database = MemoryDatabase(profile)
        cog = Progression(SimpleNamespace(db=database))
        scope = GameScope(guild_id=123, user_id=42, policy=POLICY_SERVER, mode=MODE_SERVER, scope_id=123, selection_explicit=True)
        cog._profile = lambda ctx: _async_value((scope, profile))

        sent = []

        class Ctx:
            author = SimpleNamespace(id=42, display_name="Grower")
            guild = SimpleNamespace(id=123)

            async def send(self, **kwargs):
                sent.append(kwargs)
                return SimpleNamespace(id=999)

        await Progression.prestige(cog, Ctx())
        assert "view" not in sent[0]
        assert str(PRESTIGE_REQUIRED_LEVEL) in sent[0]["embed"].description
        assert profile["level"] == 1

    run(scenario())


async def _async_value(value):
    return value


def test_hub_wires_prestige_action():
    assert "prestige" in SAFE_HUB_COMMANDS
    assert "prestige" in HUB_SINGLE_FLIGHT_ACTIONS
