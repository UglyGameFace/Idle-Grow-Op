import asyncio
from types import SimpleNamespace

import quick as quick_module
from game_data import SHOP_ITEMS
from quick import Quick
from world_modes import POLICY_SOLO, new_world_mode_config


class MemoryDatabase:
    def __init__(self):
        self.worlds = {}
        self.profiles = {}

    async def get_world(self, scope_id):
        return self.worlds.setdefault(int(scope_id), {})

    async def get_profile(self, scope_id, user_id):
        return self.profiles.setdefault((int(scope_id), int(user_id)), {})


class ContextStub:
    def __init__(self, guild_id: int, user_id: int):
        self.guild = SimpleNamespace(id=guild_id)
        self.author = SimpleNamespace(id=user_id)
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append((args, kwargs))


def test_calc_uses_resolved_game_scope_for_effective_market_multiplier():
    async def scenario():
        guild_id = 123456789012345678
        user_id = 42
        database = MemoryDatabase()
        database.worlds[guild_id] = {
            "world_mode_config": {
                **new_world_mode_config(),
                "policy": POLICY_SOLO,
                "configured": True,
            },
            "market_multiplier": 2.5,
        }
        database.profiles[(guild_id, user_id)] = {"level": 1}

        bot = SimpleNamespace(db=database)
        ctx = ContextStub(guild_id, user_id)
        cog = Quick(bot)

        await Quick.calc.callback(cog, ctx, strain="schwag")

        assert len(ctx.sent) == 1
        embed = ctx.sent[0][1]["embed"]
        assert embed.title == "📊 Analysis: Schwag"
        assert embed.footer.text == "Current Market: 125%"

    asyncio.run(scenario())

def test_calc_distinguishes_unlisted_seeds_from_free_seeds(monkeypatch):
    # Every real strain's seed is sold now; simulate an unlisted seed by
    # removing gelato from the catalog the command reads.
    unlisted_catalog = {
        name: item for name, item in SHOP_ITEMS.items() if name != "gelato seed"
    }
    monkeypatch.setattr(quick_module, "SHOP_ITEMS", unlisted_catalog)

    async def scenario():
        guild_id = 123456789012345678
        user_id = 42
        db = MemoryDatabase()
        db.worlds[guild_id] = {
            "world_mode_config": {
                **new_world_mode_config(),
                "policy": POLICY_SOLO,
                "configured": True,
            },
        }
        ctx = ContextStub(guild_id, user_id)
        cog = Quick(SimpleNamespace(db=db))

        await Quick.calc.callback(cog, ctx, strain="gelato")
        unlisted = ctx.sent[-1][1]["embed"]
        fields = {field.name: field.value for field in unlisted.fields}
        assert fields["🌱 Seed Cost"] == "Not sold in Shop"
        assert fields["📈 Net Profit"] == "Unavailable without a listed seed price"
        assert fields["💰 Est. Revenue"].startswith("$")

        await Quick.calc.callback(cog, ctx, strain="schwag")
        listed = ctx.sent[-1][1]["embed"]
        listed_fields = {field.name: field.value for field in listed.fields}
        assert listed_fields["🌱 Seed Cost"] == "$15"
        assert listed_fields["📈 Net Profit"].startswith("**$")
        assert "Unavailable" not in listed_fields["📈 Net Profit"]

    asyncio.run(scenario())
