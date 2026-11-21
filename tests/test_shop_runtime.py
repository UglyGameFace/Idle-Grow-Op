from contextlib import asynccontextmanager
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import economy as economy_module
from utils import normalize_profile_inventory
from economy import (
    Economy,
    ShopCategorySelect,
    ShopItemSelect,
    ShopQuantitySelect,
    ShopView,
)


class MemoryDatabase:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.dirty = set()

    def scope_lock(self, scope_id):
        return self.lock

    def account_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.add((int(scope_id), int(user_id)))


def test_inventory_command_shows_items_after_load_time_migration():
    async def scenario():
        cog = Economy(SimpleNamespace())
        legacy = {
            "grams": 90,
            "inventory": ["schwag seed", "schwag seed", "clay pot"],
        }
        current = {
            "grams": 90,
            "inventory": ["schwag seed"],
            "items": {"clay pot": 2},
        }
        # The scoped database manager migrates legacy lists at load time;
        # commands only ever see the canonical items map afterwards.
        assert normalize_profile_inventory(legacy) is True
        assert "inventory" not in legacy
        assert legacy["items"] == {"schwag seed": 2, "clay pot": 1}
        # A profile carrying both shapes keeps everything: list entries
        # merge into the items map instead of being silently dropped.
        assert normalize_profile_inventory(current) is True
        assert current["items"] == {"clay pot": 2, "schwag seed": 1}

        scope = SimpleNamespace(emoji="🏙️", label="Current Server World")
        ctx = SimpleNamespace(
            author=SimpleNamespace(name="Tester"),
            send=AsyncMock(),
        )

        cog._profile = AsyncMock(return_value=(scope, legacy))
        await Economy.inventory.callback(cog, ctx)
        embed = ctx.send.await_args.kwargs["embed"]
        assert embed.fields[1].name == "📦 Items"
        assert "Schwag Seed**: x2" in embed.fields[1].value
        assert "Clay Pot**: x1" in embed.fields[1].value

        ctx.send.reset_mock()
        cog._profile = AsyncMock(return_value=(scope, current))
        await Economy.inventory.callback(cog, ctx)
        embed = ctx.send.await_args.kwargs["embed"]
        assert "Clay Pot**: x2" in embed.fields[1].value
        assert "Schwag Seed**: x1" in embed.fields[1].value

    asyncio.run(scenario())


def test_purchase_item_success_uses_shared_mutation_path(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        cog = Economy(SimpleNamespace(db=db))
        scope = SimpleNamespace(scope_id=123)
        profile = {
            "grams": 500,
            "level": 1,
            "items": {},
            "daily_quests": [],
            "achievements": [],
            "stats": {},
        }
        monkeypatch.setattr(economy_module, "add_progress", lambda *args, **kwargs: None)
        monkeypatch.setattr(economy_module, "check_achievements", lambda *args, **kwargs: [])

        ok, message = await cog._purchase_item(
            scope,
            profile,
            42,
            "schwag seed",
        )

        assert ok is True
        assert profile["grams"] == 485
        assert profile["items"]["schwag seed"] == 1
        assert db.dirty == {(123, 42)}
        assert "Bought" in message

    asyncio.run(scenario())


def test_bulk_seed_purchase_is_atomic_and_counts_each_item(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        cog = Economy(SimpleNamespace(db=db))
        scope = SimpleNamespace(scope_id=123)
        progress = []
        profile = {
            "grams": 1_000,
            "level": 1,
            "items": {},
            "daily_quests": [],
            "achievements": [],
            "stats": {},
        }
        monkeypatch.setattr(
            economy_module,
            "add_progress",
            lambda user, key, amount, **kwargs: progress.append((key, amount)),
        )
        monkeypatch.setattr(economy_module, "check_achievements", lambda *args, **kwargs: [])

        ok, message = await cog._purchase_item(
            scope,
            profile,
            42,
            "schwag seed",
            quantity=25,
        )

        assert ok is True
        assert profile["grams"] == 625
        assert profile["items"]["schwag seed"] == 25
        assert progress == [("buy", 25)]
        assert db.dirty == {(123, 42)}
        assert "25x Schwag Seed" in message
        assert "$375" in message

    asyncio.run(scenario())


def test_max_affordable_seed_quantity_uses_live_wallet():
    cog = Economy(SimpleNamespace(db=MemoryDatabase()))
    profile = {"grams": 4_753_663}

    assert cog.resolve_shop_quantity(profile, "white widow seed", "max") == 950
    assert cog.resolve_shop_quantity(profile, "white widow seed", "25") == 25
    assert cog.resolve_shop_quantity(profile, "pager", "max") == 1


def test_purchase_item_rejects_locked_duplicate_and_unaffordable_without_mutation(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        cog = Economy(SimpleNamespace(db=db))
        scope = SimpleNamespace(scope_id=123)
        monkeypatch.setattr(economy_module, "add_progress", lambda *args, **kwargs: None)
        monkeypatch.setattr(economy_module, "check_achievements", lambda *args, **kwargs: [])

        locked = {"grams": 999_999, "level": 1, "items": {}}
        before_locked = dict(locked)
        ok, message = await cog._purchase_item(scope, locked, 42, "led lights")
        assert ok is False
        assert "level locked" in message.lower()
        assert locked == before_locked

        duplicate = {"grams": 999_999, "level": 50, "items": {"pager": 1}}
        before_duplicate = {
            "grams": duplicate["grams"],
            "level": duplicate["level"],
            "items": dict(duplicate["items"]),
        }
        ok, message = await cog._purchase_item(scope, duplicate, 42, "pager")
        assert ok is False
        assert "already own" in message.lower()
        assert duplicate == before_duplicate

        poor = {"grams": 0, "level": 1, "items": {}}
        before_poor = dict(poor)
        ok, message = await cog._purchase_item(scope, poor, 42, "schwag seed")
        assert ok is False
        assert "need" in message.lower()
        assert poor == before_poor

        assert db.dirty == set()

    asyncio.run(scenario())



def test_legacy_inventory_pot_upgrade_cannot_bypass_maximum_limit():
    async def scenario():
        db = MemoryDatabase()
        cog = Economy(SimpleNamespace(db=db))
        scope = SimpleNamespace(scope_id=123)
        profile = {
            "grams": 100_000,
            "level": 50,
            "inventory": ["clay pot", "clay pot", "clay pot"],
            "max_pots": 6,
        }
        normalize_profile_inventory(profile)

        ok, message = await cog._purchase_item(
            scope, profile, 42, "clay pot",
        )

        assert ok is False
        assert "maximum number" in message
        assert profile["grams"] == 100_000
        assert profile["max_pots"] == 6
        assert profile["items"]["clay pot"] == 3
        assert db.dirty == set()

        embed = cog.build_shop_embed(
            SimpleNamespace(emoji="🏙️", label="Current Server World"),
            profile,
            category="equipment",
            selected_item="clay pot",
        )
        assert "Owned:** 3" in embed.fields[0].value
        assert "Upgrade limit reached" in embed.fields[0].value

        view = ShopView(cog, 42, 123, category="equipment")
        view.rebuild(profile)
        pot_option = next(
            option
            for option in view.children[1].options
            if option.value == "clay pot"
        )
        assert "Maxed" in pot_option.description

    asyncio.run(scenario())


def test_legacy_pot_upgrade_below_limit_preserves_existing_count(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        cog = Economy(SimpleNamespace(db=db))
        scope = SimpleNamespace(scope_id=123)
        profile = {
            "grams": 100_000,
            "level": 50,
            "inventory": ["clay pot", "clay pot"],
            "max_pots": 5,
            "stats": {},
            "achievements": [],
        }
        normalize_profile_inventory(profile)
        monkeypatch.setattr(economy_module, "add_progress", lambda *args, **kwargs: None)
        monkeypatch.setattr(economy_module, "check_achievements", lambda *args, **kwargs: [])

        ok, message = await cog._purchase_item(scope, profile, 42, "clay pot")

        assert ok is True
        assert "Bought" in message
        assert profile["grams"] == 99_500
        assert profile["max_pots"] == 6
        assert profile["items"]["clay pot"] == 3
        assert db.dirty == {(123, 42)}

    asyncio.run(scenario())


def test_shop_view_has_category_item_and_transaction_controls():
    db = MemoryDatabase()
    cog = Economy(SimpleNamespace(db=db))
    profile = {"grams": 500, "level": 1, "items": {}}
    view = ShopView(cog, 42, 123)

    view.rebuild(profile)

    assert isinstance(view.children[0], ShopCategorySelect)
    assert isinstance(view.children[1], ShopItemSelect)
    assert isinstance(view.children[2], ShopQuantitySelect)
    labels = {
        child.label
        for child in view.children
        if getattr(child, "label", None)
    }
    assert {"Buy Selected", "Refresh", "Close"} <= labels


def test_slash_shop_launch_defers_before_profile_load():
    class Context:
        def __init__(self):
            self.guild = SimpleNamespace(id=123)
            self.author = SimpleNamespace(id=42)
            self.deferred = False
            self.sent = []
            self.interaction = SimpleNamespace(
                edit_original_response=AsyncMock(
                    return_value=SimpleNamespace(edit=AsyncMock())
                )
            )

        async def defer(self, *, ephemeral=False):
            assert ephemeral is True
            self.deferred = True

        async def send(self, **kwargs):
            self.sent.append(kwargs)
            return SimpleNamespace()

    async def scenario():
        cog = Economy(SimpleNamespace(db=MemoryDatabase()))
        ctx = Context()
        scope = SimpleNamespace(scope_id=123, emoji="🏙️", label="Current Server World")
        profile = {"grams": 500, "level": 1, "items": {}}

        async def profile_for_context(_ctx):
            assert ctx.deferred is True
            return scope, profile

        cog._profile = profile_for_context
        await Economy.shop.callback(cog, ctx, "all")

        assert ctx.sent == []
        ctx.interaction.edit_original_response.assert_awaited_once()
        kwargs = ctx.interaction.edit_original_response.await_args.kwargs
        assert isinstance(kwargs["view"], ShopView)

    asyncio.run(scenario())


def test_shop_buy_acknowledges_busy_before_state_load_and_refreshes_owned_panel(monkeypatch):
    class Response:
        def __init__(self):
            self.done = False
            self.edit_calls = []
            self.sent = []

        def is_done(self):
            return self.done

        async def edit_message(self, **kwargs):
            self.done = True
            self.edit_calls.append(kwargs)

        async def send_message(self, content=None, **kwargs):
            self.done = True
            self.sent.append((content, kwargs))

    class Message:
        def __init__(self):
            self.edits = []

        async def edit(self, **kwargs):
            self.edits.append(kwargs)
            return self

    async def scenario():
        db = MemoryDatabase()
        cog = Economy(SimpleNamespace(db=db))
        view = ShopView(cog, 42, 123)
        view.selected_item = "schwag seed"
        view.purchase_quantity = "10"
        profile = {
            "grams": 1_000,
            "level": 1,
            "items": {},
            "daily_quests": [],
            "achievements": [],
            "stats": {},
        }
        scope = SimpleNamespace(scope_id=123, emoji="🏙️", label="Current Server World")
        view.rebuild(profile)
        view.selected_item = "schwag seed"
        view.purchase_quantity = "10"

        response = Response()

        async def state():
            assert response.done is True
            buy = next(
                child
                for child in view.children
                if getattr(child, "label", None) == "Buying…"
            )
            assert buy.disabled is True
            return scope, profile

        view.state = state
        monkeypatch.setattr(economy_module, "add_progress", lambda *args, **kwargs: None)
        monkeypatch.setattr(economy_module, "check_achievements", lambda *args, **kwargs: [])

        owned = Message()
        view.message = owned
        interaction = SimpleNamespace(
            response=response,
            message=SimpleNamespace(
                edit=AsyncMock(side_effect=AssertionError("wrong message object"))
            ),
        )

        await view.buy_selected(interaction)

        assert len(response.edit_calls) == 1
        assert response.edit_calls[0]["view"] is view
        assert profile["items"]["schwag seed"] == 10
        assert profile["grams"] == 850
        assert len(owned.edits) == 1
        assert view.message is owned

    asyncio.run(scenario())


def test_shop_purchase_is_single_flight_under_duplicate_taps(monkeypatch):
    class Response:
        def __init__(self):
            self.done = False
            self.edit_calls = []
            self.sent = []

        def is_done(self):
            return self.done

        async def edit_message(self, **kwargs):
            self.done = True
            self.edit_calls.append(kwargs)

        async def send_message(self, content=None, **kwargs):
            self.done = True
            self.sent.append((content, kwargs))

    class Message:
        async def edit(self, **_kwargs):
            return self

    async def scenario():
        db = MemoryDatabase()
        cog = Economy(SimpleNamespace(db=db))
        profile = {
            "grams": 1_000,
            "level": 1,
            "items": {},
            "daily_quests": [],
            "achievements": [],
            "stats": {},
        }
        scope = SimpleNamespace(scope_id=123, emoji="🏙️", label="Current Server World")
        view = ShopView(cog, 42, 123)
        view.selected_item = "schwag seed"
        view.purchase_quantity = "1"
        view.rebuild(profile)
        view.selected_item = "schwag seed"
        view.purchase_quantity = "1"
        view.message = Message()

        entered = asyncio.Event()
        release = asyncio.Event()
        state_calls = 0

        async def state():
            nonlocal state_calls
            state_calls += 1
            entered.set()
            await release.wait()
            return scope, profile

        view.state = state
        monkeypatch.setattr(economy_module, "add_progress", lambda *args, **kwargs: None)
        monkeypatch.setattr(economy_module, "check_achievements", lambda *args, **kwargs: [])

        first = SimpleNamespace(response=Response(), message=None)
        second = SimpleNamespace(response=Response(), message=None)

        first_task = asyncio.create_task(view.buy_selected(first))
        await entered.wait()
        await view.buy_selected(second)

        assert state_calls == 1
        assert len(second.response.sent) == 1
        assert "No duplicate purchase was started" in second.response.sent[0][0]
        assert profile["items"] == {}

        release.set()
        await first_task

        assert profile["items"]["schwag seed"] == 1
        assert profile["grams"] == 985

    asyncio.run(scenario())


def test_shop_embed_exposes_live_wallet_level_and_selected_item():
    cog = Economy(SimpleNamespace(db=MemoryDatabase()))
    scope = SimpleNamespace(emoji="🏙️", label="Current Server World")
    profile = {
        "grams": 500,
        "level": 1,
        "items": {"schwag seed": 2},
    }

    embed = cog.build_shop_embed(
        scope,
        profile,
        category="seeds",
        selected_item="schwag seed",
        selected_quantity="25",
    )

    assert "$500" in embed.description
    assert "Level:** 1" in embed.description
    assert "Schwag Seed" in embed.fields[0].name
    assert "Owned:** 2" in embed.fields[0].value
    assert "Purchase Quantity:** x25" in embed.fields[0].value
    assert "Total:** $375" in embed.fields[0].value



def test_shop_timeout_disables_visible_controls_and_edits_message():
    class Message:
        def __init__(self):
            self.edits = []

        async def edit(self, **kwargs):
            self.edits.append(kwargs)

    async def scenario():
        cog = Economy(SimpleNamespace(db=MemoryDatabase()))
        view = ShopView(cog, 42, 123)
        view.rebuild({"grams": 500, "level": 1, "items": {}})
        message = Message()
        view.message = message

        await view.on_timeout()

        assert all(child.disabled for child in view.children)
        assert message.edits == [{"view": view}]

    asyncio.run(scenario())
