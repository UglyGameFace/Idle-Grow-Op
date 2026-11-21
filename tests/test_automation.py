import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

from automation import AUTOMATION_ITEM, Automation, automation_active, run_automation
from game_data import SHOP_ITEMS
from scoped_database import make_default_profile
from world_modes import GameScope, MODE_SERVER, POLICY_SERVER


NOW = time.time()


def scope():
    return GameScope(
        guild_id=123,
        user_id=42,
        policy=POLICY_SERVER,
        mode=MODE_SERVER,
        scope_id=123,
        selection_explicit=True,
    )


def crew_profile():
    profile = make_default_profile()
    profile["items"] = {AUTOMATION_ITEM: 1}
    return profile


def test_grow_crew_is_a_real_shop_item():
    item = SHOP_ITEMS["grow crew"]
    assert item["type"] == "automation"
    assert item["cost"] > 0
    assert item["level_req"] >= 1


def test_automation_active_requires_ownership_and_respects_toggle():
    profile = make_default_profile()
    assert not automation_active(profile)

    profile = crew_profile()
    assert automation_active(profile)

    profile["settings"]["automation_enabled"] = False
    assert not automation_active(profile)


def test_crew_harvests_replants_and_collects():
    profile = crew_profile()
    profile["plants"] = [
        {"strain": "schwag", "planted_at": NOW - 10_000, "ready_at": NOW - 5},
        {"strain": "schwag", "planted_at": NOW - 10_000, "ready_at": NOW - 5},
        {"strain": "og kush", "planted_at": NOW, "ready_at": NOW + 7200},
    ]
    profile["items"]["schwag seed"] = 5
    profile["processing_queue"] = [
        {"type": "wax", "amount": 10, "finish_time": NOW - 60},
        {"type": "rosin", "amount": 4, "finish_time": NOW + 600},
    ]

    result = run_automation(profile, {}, scope(), user_id=42, now=NOW)

    assert result == {"harvested": 2, "replanted": 2, "collected": 10}
    # The unready plant stays, and two fresh schwag were replanted.
    strains = sorted(plant["strain"] for plant in profile["plants"])
    assert strains == ["og kush", "schwag", "schwag"]
    assert profile["items"]["schwag seed"] == 3
    assert profile["flower_stash"]["schwag"] > 0
    assert profile["concentrates"] == {"wax": 10}
    assert len(profile["processing_queue"]) == 1
    assert profile["stats"]["harvested"] == 2
    assert profile["stats"]["concentrate_made"] == 10


def test_crew_respects_pot_capacity_and_seed_supply():
    profile = crew_profile()
    profile["max_pots"] = 3
    profile["plants"] = [
        {"strain": "schwag", "planted_at": NOW - 10_000, "ready_at": NOW - 5},
        {"strain": "schwag", "planted_at": NOW - 10_000, "ready_at": NOW - 5},
        {"strain": "schwag", "planted_at": NOW - 10_000, "ready_at": NOW - 5},
    ]
    profile["items"]["schwag seed"] = 1

    result = run_automation(profile, {}, scope(), user_id=42, now=NOW)

    assert result["harvested"] == 3
    assert result["replanted"] == 1
    assert len(profile["plants"]) == 1


def test_crew_does_nothing_when_off_jailed_or_unowned():
    ready = [{"strain": "schwag", "planted_at": NOW - 10_000, "ready_at": NOW - 5}]

    unowned = make_default_profile()
    unowned["plants"] = list(ready)
    assert run_automation(unowned, {}, scope(), user_id=42, now=NOW)["harvested"] == 0

    jailed = crew_profile()
    jailed["plants"] = list(ready)
    jailed["jail_until"] = NOW + 600
    assert run_automation(jailed, {}, scope(), user_id=42, now=NOW)["harvested"] == 0
    assert len(jailed["plants"]) == 1

    off = crew_profile()
    off["plants"] = list(ready)
    off["settings"]["automation_enabled"] = False
    assert run_automation(off, {}, scope(), user_id=42, now=NOW)["harvested"] == 0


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

    async def get_world(self, guild_id):
        return {"world_mode_config": {}}

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.append((scope_id, user_id))


def test_automation_command_toggles_setting():
    async def scenario():
        profile = crew_profile()
        database = MemoryDatabase(profile)
        cog = Automation(SimpleNamespace(db=database))

        sent = []

        class Ctx:
            author = SimpleNamespace(id=42, display_name="Grower")
            guild = SimpleNamespace(id=123)

            async def send(self, message, **kwargs):
                sent.append(message)
                return SimpleNamespace(id=999)

        await Automation.automation.callback(cog, Ctx(), "off")
        assert profile["settings"]["automation_enabled"] is False
        assert "OFF" in sent[-1]
        assert database.dirty == [(123, 42)]

        await Automation.automation.callback(cog, Ctx(), "on")
        assert profile["settings"]["automation_enabled"] is True
        assert "ON" in sent[-1]

        await Automation.automation.callback(cog, Ctx(), "status")
        assert "working" in sent[-1]

    asyncio.run(scenario())


def test_automation_command_refuses_toggle_without_crew():
    async def scenario():
        profile = make_default_profile()
        database = MemoryDatabase(profile)
        cog = Automation(SimpleNamespace(db=database))

        sent = []

        class Ctx:
            author = SimpleNamespace(id=42, display_name="Grower")
            guild = SimpleNamespace(id=123)

            async def send(self, message, **kwargs):
                sent.append(message)
                return SimpleNamespace(id=999)

        await Automation.automation.callback(cog, Ctx(), "on")
        assert "don't own" in sent[-1]
        assert database.dirty == []

    asyncio.run(scenario())
