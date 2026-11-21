import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from crime import Crime
from economy_integrity import calculate_crew_power
from social import Social
from world_mode_contracts import POLICY_SERVER, new_world_mode_config


def test_crew_power_matches_the_shared_formula():
    assert calculate_crew_power([]) == 0.0
    assert calculate_crew_power([1]) == 0.1
    # Three level-50 veterans outpower ten level-1 members by a wide margin.
    assert calculate_crew_power([50, 50, 50]) > calculate_crew_power([1] * 10) * 20
    # Crime's heist/raid power delegates to the same function.
    assert Crime._calc_power([50, 50, 50]) == calculate_crew_power([50, 50, 50])


class MemoryDatabase:
    def __init__(self):
        self.lock = asyncio.Lock()
        config = new_world_mode_config()
        config.update({"policy": POLICY_SERVER, "configured": True})
        self.world = {
            "world_mode_config": config,
            "crews": {},
            "district": {
                "owner_crew_id": None,
                "owner_name": None,
                "multiplier": 1.0,
                "expires_at": 0,
            },
        }
        self.profiles = {}
        self.dirty_worlds = set()

    def scope_lock(self, scope_id):
        return self.lock

    def account_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    async def get_world(self, scope_id):
        return self.world

    async def get_profile(self, scope_id, user_id):
        return self.profiles.setdefault(
            (int(scope_id), int(user_id)),
            {"level": 1, "crew_id": None, "grams": 500, "items": {}, "stats": {}},
        )

    def mark_profile_dirty(self, scope_id, user_id):
        pass

    def mark_world_dirty(self, scope_id):
        self.dirty_worlds.add(int(scope_id))


class ContextStub:
    def __init__(self, user_id):
        self.author = SimpleNamespace(id=user_id, mention=f"<@{user_id}>")
        self.guild = SimpleNamespace(id=123)
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append((args, kwargs))


def _crew(database, crew_id, name, member_ids, levels):
    database.world["crews"][crew_id] = {
        "name": name,
        "owner": member_ids[0],
        "members": list(member_ids),
        "bank": 0,
        "cooldowns": {},
    }
    for member_id, level in zip(member_ids, levels):
        database.profiles[(123, member_id)] = {
            "level": level,
            "crew_id": crew_id,
            "grams": 500,
            "items": {},
            "stats": {},
        }


def test_veteran_crew_beats_alt_army_for_the_district():
    async def scenario():
        database = MemoryDatabase()
        cog = Social(SimpleNamespace(db=database))
        # Defenders: ten level-1 members holding the district.
        _crew(database, "alts", "Alt Army", list(range(100, 110)), [1] * 10)
        # Attackers: three level-50 veterans.
        _crew(database, "vets", "Veterans", [42, 43, 44], [50, 50, 50])
        database.world["district"].update(
            {"owner_crew_id": "alts", "owner_name": "Alt Army", "multiplier": 1.10, "expires_at": 9_999_999_999}
        )

        ctx = ContextStub(42)
        await Social.crew_war.callback(cog, ctx)

        assert database.world["district"]["owner_crew_id"] == "vets"
        message = ctx.sent[-1][0][0]
        assert "WAR" in message and "power" in message
        commander = database.profiles[(123, 42)]
        assert commander["stats"]["wars_won"] == 1
        assert "first_war" in commander["achievements"]

    asyncio.run(scenario())


def test_war_on_empty_district_still_claims_without_a_fight():
    async def scenario():
        database = MemoryDatabase()
        cog = Social(SimpleNamespace(db=database))
        _crew(database, "solo", "Solo Crew", [42], [5])

        ctx = ContextStub(42)
        await Social.crew_war.callback(cog, ctx)

        assert database.world["district"]["owner_crew_id"] == "solo"
        assert "claimed the empty district" in ctx.sent[-1][0][0]

    asyncio.run(scenario())
