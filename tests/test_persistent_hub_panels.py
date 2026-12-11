"""Persistent hub panels (audit finding B1).

After a bot restart, no GameHubView is tracked for an already-open panel.
These tests prove the three parts of the fix:

1. Every hub panel renders components with stable scheme custom_ids.
2. The DynamicItem templates registered at startup dispatch a press on
   an orphaned panel to a fresh, rehydrated GameHubView — page select,
   action button, and steal-target-then-Rob — with the owner+guild gate
   intact.
3. When the panel's own view is still tracked (the normal flow), the
   dynamic path stands down and never answers a press twice.
"""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

import game_hub as game_hub_module
from game_hub import GameHub, GameHubView
from hub_components import (
    HUB_DYNAMIC_ITEM_TYPES,
    HubActionButton,
    HubActionButtonDynamic,
    HubPageSelect,
    HubPageSelectDynamic,
    HubStealTargetSelect,
    HubStealTargetSelectDynamic,
    _recovered_panel_state,
)
from hub_shared import HUB_PAGES, hub_custom_id, parse_hub_custom_id
from world_modes import GameScope, MODE_SERVER, POLICY_SERVER


GUILD_ID = 123
OWNER_ID = 42
TARGET_ID = 777


def scope():
    return GameScope(
        guild_id=GUILD_ID,
        user_id=OWNER_ID,
        policy=POLICY_SERVER,
        mode=MODE_SERVER,
        scope_id=GUILD_ID,
        selection_explicit=True,
    )


def profile():
    return {
        "grams": 5_000,
        "dirty_cash": 250,
        "level": 50,
        "xp": 0,
        "plants": [],
        "items": {"schwag seed": 5},
        "processing_queue": [],
        "stats": {},
    }


class FakeResponse:
    def __init__(self):
        self.done = False
        self.sent = []
        self.defer = AsyncMock(side_effect=self._defer)
        self.send_message = AsyncMock(side_effect=self._send_message)
        self.edit_message = AsyncMock(side_effect=self._edit_message)

    def is_done(self):
        return self.done

    async def _defer(self, **_kwargs):
        self.done = True

    async def _send_message(self, message, **_kwargs):
        self.done = True
        self.sent.append(message)

    async def _edit_message(self, **_kwargs):
        self.done = True


class FakeStore:
    def __init__(self, tracked):
        self.tracked = tracked

    def is_message_tracked(self, _message_id):
        return self.tracked


def make_interaction(*, user_id=OWNER_ID, tracked=False, message=None):
    cog = GameHub(SimpleNamespace(db=None))
    cog.state = AsyncMock(return_value=(scope(), profile(), {}))
    bot = SimpleNamespace(
        get_cog=lambda name: cog if name == "GameHub" else None,
        _connection=SimpleNamespace(_view_store=FakeStore(tracked)),
        report_command_error=AsyncMock(),
    )
    if message is None:
        message = SimpleNamespace(id=999, components=[], edit=AsyncMock(return_value=None))
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        guild_id=GUILD_ID,
        guild=SimpleNamespace(id=GUILD_ID),
        client=bot,
        message=message,
        response=FakeResponse(),
        followup=SimpleNamespace(send=AsyncMock()),
        original_response=AsyncMock(return_value=message),
    )
    return interaction, cog


async def build_dynamic(cls, custom_id, inner):
    """Construct a DynamicItem exactly as the dispatcher's factory call does."""
    match = cls.__discord_ui_compiled_template__.fullmatch(custom_id)
    assert match is not None, custom_id
    return await cls.from_custom_id(None, inner, match)


def live_view_class():
    """The GameHubView class the production code resolves right now.

    Other suites reload the game_hub module, which can leave a second
    module object in play; the dynamic callbacks import game_hub lazily
    at press time, so assertions must compare against the live class.
    """
    return sys.modules["game_hub"].GameHubView


def page_component(default_page):
    options = [
        SimpleNamespace(value=key, default=key == default_page)
        for key, _label, _emoji in HUB_PAGES
    ]
    return SimpleNamespace(
        children=[
            SimpleNamespace(
                custom_id=hub_custom_id(GUILD_ID, OWNER_ID, "page"),
                options=options,
            )
        ]
    )


# ---------------------------------------------------------------------------
# 1. Serialization proof
# ---------------------------------------------------------------------------


def test_every_hub_page_renders_only_scheme_custom_ids():
    for page, _label, _emoji in HUB_PAGES:
        view = GameHubView(SimpleNamespace(), OWNER_ID, GUILD_ID, page=page)
        view.rebuild(scope(), profile(), {})
        assert view.children, page
        kinds = set()
        for child in view.children:
            parsed = parse_hub_custom_id(child.custom_id)
            assert parsed is not None, (page, child.custom_id)
            guild_id, owner_id, kind, _action = parsed
            assert (guild_id, owner_id) == (GUILD_ID, OWNER_ID)
            kinds.add(kind)
        assert "page" in kinds, page
        assert "act" in kinds, page


def test_custom_id_scheme_round_trip_and_length():
    longest = hub_custom_id(
        99999999999999999999, 88888888888888888888, "act", "crew_deposit_modal"
    )
    assert len(longest) <= 100
    assert parse_hub_custom_id(longest) == (
        99999999999999999999,
        88888888888888888888,
        "act",
        "crew_deposit_modal",
    )
    assert parse_hub_custom_id(hub_custom_id(1, 2, "steal")) == (1, 2, "steal", None)
    # Pre-upgrade panels carried auto-generated ids; they must not parse.
    assert parse_hub_custom_id("ceee55f3b7447eccdb412e6abaec845c") is None
    assert parse_hub_custom_id(None) is None
    assert parse_hub_custom_id("gh1:123:42:act") is None


def test_dynamic_items_register_into_a_real_bot_store():
    async def scenario():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        await game_hub_module.setup(bot)
        store = bot._connection._view_store
        assert len(store._dynamic_items) == len(HUB_DYNAMIC_ITEM_TYPES) == 7
        samples = [
            hub_custom_id(GUILD_ID, OWNER_ID, "page"),
            hub_custom_id(GUILD_ID, OWNER_ID, "seed"),
            hub_custom_id(GUILD_ID, OWNER_ID, "qty"),
            hub_custom_id(GUILD_ID, OWNER_ID, "conc"),
            hub_custom_id(GUILD_ID, OWNER_ID, "steal"),
            hub_custom_id(GUILD_ID, OWNER_ID, "casino"),
            hub_custom_id(GUILD_ID, OWNER_ID, "act", "steal_selected"),
        ]
        for sample in samples:
            assert any(
                pattern.fullmatch(sample) for pattern in store._dynamic_items
            ), sample
        assert bot.get_cog("GameHub") is not None

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 2. Restart-dispatch proof (no in-memory GameHubView anywhere)
# ---------------------------------------------------------------------------


def test_restart_page_select_press_rehydrates_and_refreshes():
    async def scenario():
        interaction, cog = make_interaction()
        dummy = GameHubView(SimpleNamespace(), OWNER_ID, GUILD_ID)
        inner = HubPageSelect(dummy)
        inner._values = ["crime"]
        item = await build_dynamic(
            HubPageSelectDynamic, hub_custom_id(GUILD_ID, OWNER_ID, "page"), inner
        )

        await item.callback(interaction)

        cog.state.assert_awaited()
        interaction.response.defer.assert_awaited()
        edit = interaction.message.edit
        edit.assert_awaited_once()
        view = edit.await_args.kwargs["view"]
        assert isinstance(view, live_view_class())
        assert view.page == "crime"
        assert (view.guild_id, view.owner_id) == (GUILD_ID, OWNER_ID)
        # The re-rendered crime panel carries the picker and scheme ids.
        assert any(
            isinstance(child, HubStealTargetSelect) for child in view.children
        )
        assert all(
            parse_hub_custom_id(child.custom_id) is not None
            for child in view.children
        )

    asyncio.run(scenario())


def test_restart_button_press_recovers_page_from_payload():
    async def scenario():
        message = SimpleNamespace(
            id=999,
            components=[page_component("grow")],
            edit=AsyncMock(return_value=None),
        )
        interaction, cog = make_interaction(message=message)
        inner = HubActionButton(
            action="refresh",
            label="Refresh",
            emoji="🔄",
            style=discord.ButtonStyle.secondary,
            row=4,
            custom_id=hub_custom_id(GUILD_ID, OWNER_ID, "act", "refresh"),
        )
        item = await build_dynamic(
            HubActionButtonDynamic,
            hub_custom_id(GUILD_ID, OWNER_ID, "act", "refresh"),
            inner,
        )

        await item.callback(interaction)

        edit = message.edit
        edit.assert_awaited()
        view = edit.await_args.kwargs["view"]
        assert isinstance(view, live_view_class())
        assert view.page == "grow"

    asyncio.run(scenario())


def test_restart_steal_select_then_rob_on_rehydrated_views():
    async def scenario():
        # Press 1: pick the target on an orphaned crime panel.
        interaction, cog = make_interaction()
        dummy = GameHubView(SimpleNamespace(), OWNER_ID, GUILD_ID, page="crime")
        inner = HubStealTargetSelect(dummy)
        inner._values = [SimpleNamespace(id=TARGET_ID)]
        item = await build_dynamic(
            HubStealTargetSelectDynamic,
            hub_custom_id(GUILD_ID, OWNER_ID, "steal"),
            inner,
        )
        await item.callback(interaction)
        edited_view = interaction.message.edit.await_args.kwargs["view"]
        assert edited_view.selected_steal_target.id == TARGET_ID

        # Press 2: Rob Selected on the panel as Discord now renders it —
        # the picked target survives only as the picker's default value.
        steal_component = SimpleNamespace(
            custom_id=hub_custom_id(GUILD_ID, OWNER_ID, "steal"),
            default_values=[SimpleNamespace(id=TARGET_ID)],
        )
        message = SimpleNamespace(
            id=999,
            components=[
                page_component("crime"),
                SimpleNamespace(children=[steal_component]),
            ],
            edit=AsyncMock(return_value=None),
        )
        interaction2, _cog2 = make_interaction(message=message)
        inner2 = HubActionButton(
            action="steal_selected",
            label="Rob Selected",
            emoji="🔫",
            style=discord.ButtonStyle.secondary,
            row=2,
            custom_id=hub_custom_id(GUILD_ID, OWNER_ID, "act", "steal_selected"),
        )
        item2 = await build_dynamic(
            HubActionButtonDynamic,
            hub_custom_id(GUILD_ID, OWNER_ID, "act", "steal_selected"),
            inner2,
        )

        run_command = AsyncMock()
        view_class = live_view_class()
        original = view_class.run_command
        view_class.run_command = run_command
        try:
            await item2.callback(interaction2)
        finally:
            view_class.run_command = original

        run_command.assert_awaited_once()
        args, kwargs = run_command.await_args
        assert args[1] == "steal"
        assert kwargs["target"].id == TARGET_ID

    asyncio.run(scenario())


def test_restart_press_from_another_user_is_rejected():
    async def scenario():
        interaction, cog = make_interaction(user_id=999999)
        dummy = GameHubView(SimpleNamespace(), OWNER_ID, GUILD_ID)
        inner = HubPageSelect(dummy)
        inner._values = ["crime"]
        item = await build_dynamic(
            HubPageSelectDynamic, hub_custom_id(GUILD_ID, OWNER_ID, "page"), inner
        )

        await item.callback(interaction)

        interaction.response.send_message.assert_awaited_once()
        sent = interaction.response.send_message.await_args.args[0]
        assert "another player or server" in sent
        cog.state.assert_not_awaited()
        interaction.message.edit.assert_not_awaited()

    asyncio.run(scenario())


def test_dynamic_path_stands_down_while_live_view_is_tracked():
    async def scenario():
        interaction, cog = make_interaction(tracked=True)
        dummy = GameHubView(SimpleNamespace(), OWNER_ID, GUILD_ID)
        inner = HubPageSelect(dummy)
        inner._values = ["crime"]
        item = await build_dynamic(
            HubPageSelectDynamic, hub_custom_id(GUILD_ID, OWNER_ID, "page"), inner
        )

        await item.callback(interaction)

        interaction.response.send_message.assert_not_awaited()
        interaction.response.defer.assert_not_awaited()
        cog.state.assert_not_awaited()
        interaction.message.edit.assert_not_awaited()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. Payload state recovery
# ---------------------------------------------------------------------------


def test_recovered_panel_state_reads_rendered_defaults():
    rows = [
        page_component("lab"),
        SimpleNamespace(
            children=[
                SimpleNamespace(
                    custom_id=hub_custom_id(GUILD_ID, OWNER_ID, "conc"),
                    options=[
                        SimpleNamespace(value="hash", default=False),
                        SimpleNamespace(value="wax", default=True),
                    ],
                ),
                SimpleNamespace(
                    custom_id=hub_custom_id(GUILD_ID, OWNER_ID, "steal"),
                    default_values=[SimpleNamespace(id=TARGET_ID)],
                ),
                SimpleNamespace(custom_id="unrelated", options=[]),
            ]
        ),
    ]
    recovered = _recovered_panel_state(SimpleNamespace(components=rows))
    assert recovered == {"page": "lab", "conc": "wax", "steal": TARGET_ID}
    assert _recovered_panel_state(SimpleNamespace(components=[])) == {}
    assert _recovered_panel_state(None) == {}
