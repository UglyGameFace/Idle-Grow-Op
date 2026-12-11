"""Audit finding C8: sell read the market multiplier before the lock.

The market multiplier (and the world it comes from) used to be read
before ``scope_lock`` was taken, so a price tick landing while the sale
waited for the lock still sold at the stale pre-lock price. The read
now happens inside the lock. This harness makes lock acquisition land
the tick: a sale that starts at a 1.0 market and ticks to 2.0 while
waiting must be priced exactly like a sale that starts at 2.0.
"""

import asyncio
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import economy as economy_module
from economy import Economy


class _FakeDB:
    def __init__(self, profile, world, *, tick_to=None):
        self.profile = profile
        self.world = world
        self.tick_to = tick_to
        self.dirty = []

    async def get_profile(self, scope_id, user_id):
        return self.profile

    async def get_world(self, scope_id):
        return self.world

    def scope_lock(self, scope_id):
        db = self

        @asynccontextmanager
        async def _lock():
            # The price tick lands while the sale waits for the lock.
            if db.tick_to is not None:
                db.world["market_multiplier"] = db.tick_to
            yield

        return _lock()

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.append((scope_id, user_id))


def _profile():
    return {
        "grams": 0,
        "flower_stash": {"schwag": 10},
        "stats": {},
        "achievements": [],
        "level": 1,
        "xp": 0,
        "items": {},
    }


async def _sell_unit_price(monkeypatch, *, start_multiplier, tick_to=None):
    world = {"market_multiplier": start_multiplier, "district": {}}
    db = _FakeDB(_profile(), world, tick_to=tick_to)
    cog = Economy(SimpleNamespace(db=db))
    scope = SimpleNamespace(scope_id=123, multiplayer=False, solo=False)

    async def fake_resolve_scope(db_, guild_id, user_id):
        return scope

    monkeypatch.setattr(economy_module, "resolve_game_scope", fake_resolve_scope)
    ctx = SimpleNamespace(
        guild=SimpleNamespace(id=123),
        author=SimpleNamespace(id=42),
        send=AsyncMock(),
    )
    await cog.sell(ctx, "all")
    embed = ctx.send.await_args.kwargs["embed"]
    sold = next(field.value for field in embed.fields if field.name == "Sold")
    match = re.search(r"\$([0-9,]+)/g", sold)
    assert match is not None, sold
    return int(match.group(1).replace(",", ""))


def test_sell_prices_at_the_multiplier_inside_the_lock(monkeypatch):
    async def scenario():
        ticked = await _sell_unit_price(
            monkeypatch, start_multiplier=1.0, tick_to=2.0
        )
        fresh = await _sell_unit_price(monkeypatch, start_multiplier=2.0)
        stale = await _sell_unit_price(monkeypatch, start_multiplier=1.0)
        # The tick that landed during the lock wait is the price used.
        assert ticked == fresh
        # Sanity: the multiplier really flows into the price.
        assert stale < fresh

    asyncio.run(scenario())
