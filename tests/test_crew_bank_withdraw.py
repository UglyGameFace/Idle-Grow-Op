import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from social import Social
from world_mode_contracts import POLICY_SERVER, new_world_mode_config


class MemoryDatabase:
    def __init__(self):
        self.lock = asyncio.Lock()
        config = new_world_mode_config()
        config.update({"policy": POLICY_SERVER, "configured": True})
        self.world = {
            "world_mode_config": config,
            "crews": {
                "777": {
                    "id": "777",
                    "name": "Bank Crew",
                    "owner_id": 42,
                    "members": [42, 43],
                    "bank": 10_000,
                    "level": 1,
                }
            },
            "district": {},
        }
        self.profiles = {
            (123, 42): {"level": 10, "crew_id": "777", "grams": 1_000, "items": {}, "stats": {}},
            (123, 43): {"level": 10, "crew_id": "777", "grams": 1_000, "items": {}, "stats": {}},
        }
        self.dirty_profiles = set()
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
            {"level": 1, "crew_id": None, "grams": 0, "items": {}, "stats": {}},
        )

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty_profiles.add((int(scope_id), int(user_id)))

    def mark_world_dirty(self, scope_id):
        self.dirty_worlds.add(int(scope_id))


class ContextStub:
    def __init__(self, user_id):
        self.author = SimpleNamespace(id=user_id, mention=f"<@{user_id}>")
        self.guild = SimpleNamespace(id=123)
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append((args, kwargs))


def _withdraw(database, user_id, amount):
    async def scenario():
        cog = Social(SimpleNamespace(db=database))
        ctx = ContextStub(user_id)
        await Social.crew_withdraw.callback(cog, ctx, amount)
        return ctx

    return asyncio.run(scenario())


def test_owner_can_withdraw_from_crew_bank():
    database = MemoryDatabase()
    ctx = _withdraw(database, 42, 4_000)
    assert database.world["crews"]["777"]["bank"] == 6_000
    assert database.profiles[(123, 42)]["grams"] == 5_000
    assert "Withdrew $4,000" in ctx.sent[-1][0][0]


def test_non_owner_cannot_withdraw():
    database = MemoryDatabase()
    ctx = _withdraw(database, 43, 4_000)
    assert database.world["crews"]["777"]["bank"] == 10_000
    assert database.profiles[(123, 43)]["grams"] == 1_000
    assert "Only the crew owner" in ctx.sent[-1][0][0]


def test_withdraw_cannot_exceed_bank():
    database = MemoryDatabase()
    ctx = _withdraw(database, 42, 99_999)
    assert database.world["crews"]["777"]["bank"] == 10_000
    assert database.profiles[(123, 42)]["grams"] == 1_000
    assert "doesn't have that much" in ctx.sent[-1][0][0]
