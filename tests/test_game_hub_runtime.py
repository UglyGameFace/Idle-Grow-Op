from contextlib import asynccontextmanager
import asyncio
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from farming import Farming

import game_hub as game_hub_module
from game_hub import (
    GameHub,
    GameResponder,
    CASINO_GAMES,
    GameHubView,
    HubActionModal,
    HubAuctionListModal,
    HubBidModal,
    HubCasinoBetModal,
    HubCasinoGameSelect,
    HubConcentrateSelect,
    HubCrewCreateModal,
    HubCrewDepositModal,
    HubCrewJoinModal,
    HubLaunderModal,
    HubProcessModal,
    HubPlantQuantitySelect,
    HubStealTargetSelect,
    SAFE_HUB_COMMANDS,
    _keno_bet_token,
)
from game_data import CONCENTRATE_TYPES
from utils import normalize_profile_inventory
from world_modes import GameScope, MODE_SERVER, POLICY_SERVER, new_world_mode_config


def scope():
    return GameScope(
        guild_id=123,
        user_id=42,
        policy=POLICY_SERVER,
        mode=MODE_SERVER,
        scope_id=123,
        selection_explicit=True,
    )



def test_hub_modals_route_unhandled_submission_errors_to_guild_reporter():
    class Response:
        def __init__(self, acknowledged):
            self.done = acknowledged
            self.messages = []

        def is_done(self):
            return self.done

        async def send_message(self, message, *, ephemeral):
            assert not self.done
            self.done = True
            self.messages.append((message, ephemeral))

    async def scenario():
        for modal_class, args in (
            (HubBidModal, ()),
            (HubAuctionListModal, ()),
            (HubLaunderModal, ()),
            (HubProcessModal, ("hash",)),
            (HubCrewCreateModal, ()),
            (HubCrewJoinModal, ()),
            (HubCrewDepositModal, ()),
            (HubCasinoBetModal, ("slots",)),
        ):
            for acknowledged in (False, True):
                reporter = AsyncMock()
                bot = SimpleNamespace(report_command_error=reporter)
                view = GameHubView(SimpleNamespace(bot=bot), 42, 123)
                modal = modal_class(view, *args)
                assert isinstance(modal, HubActionModal)
                response = Response(acknowledged)
                followup = SimpleNamespace(send=AsyncMock())
                interaction = SimpleNamespace(
                    guild_id=123,
                    user=SimpleNamespace(id=42),
                    response=response,
                    followup=followup,
                )

                await modal.on_error(interaction, RuntimeError("submission failed"))

                reporter.assert_awaited_once_with(
                    guild_id=123,
                    title="Game Hub modal interaction failure",
                    description=(
                        f"surface=Game Hub modal control={modal.title} "
                        "guild=123 user=42 error_type=RuntimeError"
                    ),
                )
                if acknowledged:
                    assert response.messages == []
                    followup.send.assert_awaited_once_with(
                        "❌ This panel action failed. Please try again or reopen the panel.",
                        ephemeral=True,
                    )
                else:
                    assert response.done is True
                    assert len(response.messages) == 1
                    assert "panel action failed" in response.messages[0][0]
                    assert response.messages[0][1] is True
                    followup.send.assert_not_awaited()

    asyncio.run(scenario())




def test_hub_context_send_omits_none_view_for_first_response_and_followup():
    class Response:
        def __init__(self, acknowledged):
            self.done = acknowledged
            self.sent = []

        def is_done(self):
            return self.done

        async def send_message(self, *, content=None, **kwargs):
            if "view" in kwargs and kwargs["view"] is None:
                raise TypeError("discord.py does not accept view=None")
            self.sent.append((content, kwargs))
            self.done = True

    class Followup:
        def __init__(self):
            self.sent = []

        async def send(self, *, content=None, **kwargs):
            if "view" in kwargs and kwargs["view"] is None:
                raise TypeError("expected view parameter to be of type View")
            self.sent.append((content, kwargs))
            return SimpleNamespace(kind="followup")

    async def scenario():
        for acknowledged in (False, True):
            for supplied_view in (None, discord.ui.View()):
                response = Response(acknowledged)
                followup = Followup()
                original = SimpleNamespace(kind="original")
                interaction = SimpleNamespace(
                    user=SimpleNamespace(id=42),
                    guild=SimpleNamespace(id=123),
                    channel=SimpleNamespace(id=456),
                    message=None,
                    created_at=datetime.datetime.now(datetime.timezone.utc),
                    response=response,
                    followup=followup,
                    original_response=AsyncMock(return_value=original),
                )
                ctx = GameResponder(
                    SimpleNamespace(), interaction, SimpleNamespace()
                )
                sent = await ctx.send(
                    embed="world-mode status",
                    view=supplied_view,
                    ephemeral=False,
                )
                if acknowledged:
                    assert sent.kind == "followup"
                    assert not response.sent
                    assert len(followup.sent) == 1
                    _, kwargs = followup.sent[0]
                    assert kwargs["wait"] is True
                    interaction.original_response.assert_not_awaited()
                else:
                    assert sent is original
                    assert len(response.sent) == 1
                    _, kwargs = response.sent[0]
                    assert not followup.sent
                    interaction.original_response.assert_awaited_once()
                assert kwargs["ephemeral"] is True
                assert kwargs["embed"] == "world-mode status"
                if supplied_view is None:
                    assert "view" not in kwargs
                else:
                    assert kwargs["view"] is supplied_view

    asyncio.run(scenario())


def test_world_mode_command_through_hub_handles_non_choice_none_view(monkeypatch):
    import world_modes
    from world_modes import WorldModes

    class Response:
        def is_done(self):
            return True

    async def scenario():
        database = SimpleNamespace(get_world=AsyncMock(return_value={}))
        bot = SimpleNamespace(db=database)
        # This is the real command callback routed through the real
        # GameResponder used by the Game Hub command dispatcher.
        monkeypatch.setattr(
            world_modes,
            "build_player_mode_embed",
            AsyncMock(return_value="status embed"),
        )
        delivered = []

        async def send(content=None, **kwargs):
            assert kwargs.get("view", "omitted") is not None
            delivered.append((content, kwargs))
            return SimpleNamespace()

        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42),
            guild=SimpleNamespace(id=123),
            channel=SimpleNamespace(id=456),
            message=None,
            created_at=datetime.datetime.now(datetime.timezone.utc),
            response=Response(),
            followup=SimpleNamespace(send=send),
        )
        ctx = GameResponder(bot, interaction, WorldModes.world_mode)
        await WorldModes.world_mode.callback(WorldModes(bot), ctx)

        database.get_world.assert_awaited_once_with(123)
        assert len(delivered) == 1
        assert delivered[0][1]["embed"] == "status embed"
        assert "view" not in delivered[0][1]
        assert delivered[0][1]["ephemeral"] is True
        assert delivered[0][1]["wait"] is True

    asyncio.run(scenario())

def test_hub_allowlist_excludes_privileged_or_destructive_admin_surfaces():
    # "setup" is deliberately NOT in this list: its callback self-gates on
    # Manage Server before doing anything, so routing it through the
    # panel grants nobody new power. The owner-admin surfaces below have
    # no such internal gate and must never be panel-routed.
    assert "sync" not in SAFE_HUB_COMMANDS
    assert "wipeuser" not in SAFE_HUB_COMMANDS
    assert "setmoney" not in SAFE_HUB_COMMANDS


def test_refresh_original_prefers_owned_interaction_message_for_ephemeral_hub():
    class OwnedInteractionMessage:
        def __init__(self):
            self.edits = []

        async def edit(self, **kwargs):
            self.edits.append(kwargs)
            return self

    class ComponentMessage:
        async def edit(self, **_kwargs):
            raise AssertionError(
                "component interaction.message must not be used to edit the ephemeral Hub"
            )

    async def scenario():
        profile = {
            "grams": 500,
            "level": 1,
            "xp": 0,
            "plants": [],
            "items": {},
            "flower_stash": {},
            "concentrates": {},
        }
        cog = SimpleNamespace(
            state=AsyncMock(return_value=(scope(), profile, {})),
            build_embed=lambda *_args, **_kwargs: "embed",
        )
        view = GameHubView(cog, 42, 123)
        owned = OwnedInteractionMessage()
        view.message = owned
        interaction = SimpleNamespace(message=ComponentMessage())

        await view.refresh_original(interaction)

        cog.state.assert_awaited_once_with(123, 42)
        assert owned.edits == [{"embed": "embed", "view": view}]
        assert view.message is owned

    asyncio.run(scenario())


def test_component_hub_action_uses_context_checks_not_hybrid_baton(monkeypatch):
    # These three pin the framework FALLBACK dispatch; "help" itself is
    # a registry action now, so empty the registry to reach the fallback.
    monkeypatch.setattr(game_hub_module, "PANEL_ACTIONS", {})
    class ProbeCog(commands.Cog):
        def __init__(self):
            self.seen_check_context = None
            self.callback_context = None

        async def cog_check(self, ctx):
            self.seen_check_context = ctx
            return getattr(getattr(ctx, "guild", None), "id", None) == 123

        @commands.hybrid_command(name="help")
        async def help_command(self, ctx):
            self.callback_context = ctx
            await ctx.send("ok")

    class Response:
        def __init__(self):
            self.done = False

        def is_done(self):
            return self.done

        async def defer(self, **_kwargs):
            self.done = True

        async def send_message(self, **_kwargs):
            self.done = True

    class Followup:
        def __init__(self):
            self.messages = []

        async def send(self, content=None, **kwargs):
            self.messages.append((content, kwargs))
            return SimpleNamespace()

    async def scenario():
        bot = commands.Bot(
            command_prefix="!",
            intents=discord.Intents.none(),
            help_command=None,
        )
        probe = ProbeCog()
        await bot.add_cog(probe)
        command = bot.get_command("help")
        assert command is not None

        response = Response()
        followup = Followup()
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42),
            guild=SimpleNamespace(id=123),
            guild_id=123,
            channel=SimpleNamespace(id=456),
            message=None,
            created_at=datetime.datetime.now(datetime.timezone.utc),
            response=response,
            followup=followup,
            client=bot,
            # Component interactions never receive the Context baton that
            # HybridAppCommand._check_can_run expects.
            _baton=discord.utils.MISSING,
        )

        game_hub = GameHub(bot)
        view = GameHubView(game_hub, 42, 123)
        view.refresh_original = AsyncMock()

        await view.run_command(interaction, "help")

        assert isinstance(probe.seen_check_context, GameResponder)
        assert probe.callback_context is probe.seen_check_context
        assert followup.messages[0][0] == "ok"
        view.refresh_original.assert_awaited_once_with(interaction)

    asyncio.run(scenario())


def test_slash_game_launch_defers_before_loading_state():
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
        bot = SimpleNamespace(
            db=SimpleNamespace(
                scope_lock=lambda scope_id: asyncio.Lock(),
                mark_profile_dirty=lambda scope_id, user_id: None,
            )
        )
        cog = GameHub(bot)
        ctx = Context()

        async def state(guild_id, user_id):
            assert ctx.deferred is True
            assert (guild_id, user_id) == (123, 42)
            return scope(), {
                "grams": 500,
                "level": 1,
                "xp": 0,
                "plants": [],
                "items": {},
                "flower_stash": {},
                "concentrates": {},
            }, {}

        cog.state = state
        await cog._send_hub_from_context(ctx)

        assert ctx.sent == []
        ctx.interaction.edit_original_response.assert_awaited_once()
        kwargs = ctx.interaction.edit_original_response.await_args.kwargs
        assert isinstance(kwargs["view"], GameHubView)

    asyncio.run(scenario())


def test_onboarding_game_launch_defers_component_before_loading_state():
    class Response:
        def __init__(self):
            self.deferred = False

        async def defer(self, *, ephemeral=False, thinking=False):
            assert ephemeral is True
            assert thinking is True
            self.deferred = True

        async def send_message(self, *args, **kwargs):
            raise AssertionError("guild Hub launch should defer, not send before state load")

    async def scenario():
        bot = SimpleNamespace(
            db=SimpleNamespace(
                scope_lock=lambda scope_id: asyncio.Lock(),
                mark_profile_dirty=lambda scope_id, user_id: None,
            )
        )
        cog = GameHub(bot)
        response = Response()
        interaction = SimpleNamespace(
            guild_id=123,
            user=SimpleNamespace(id=42),
            response=response,
            edit_original_response=AsyncMock(
                return_value=SimpleNamespace(edit=AsyncMock())
            ),
        )

        async def state(guild_id, user_id):
            assert response.deferred is True
            assert (guild_id, user_id) == (123, 42)
            return scope(), {
                "grams": 500,
                "level": 1,
                "xp": 0,
                "plants": [],
                "items": {},
                "flower_stash": {},
                "concentrates": {},
            }, {}

        cog.state = state
        await cog.send_hub_interaction(interaction)

        interaction.edit_original_response.assert_awaited_once()
        kwargs = interaction.edit_original_response.await_args.kwargs
        assert isinstance(kwargs["view"], GameHubView)

    asyncio.run(scenario())


def test_game_menu_and_play_launchers_delegate_to_one_hub_path():
    async def scenario():
        cog = GameHub(SimpleNamespace())
        ctx = SimpleNamespace()
        shared = AsyncMock()
        cog._send_hub_from_context = shared

        await GameHub.game.callback(cog, ctx)
        await GameHub.menu.callback(cog, ctx)
        await GameHub.play.callback(cog, ctx)

        assert shared.await_count == 3
        assert all(call.args == (ctx,) for call in shared.await_args_list)

    asyncio.run(scenario())


def test_hub_refresh_defers_before_state_load_and_edits_owned_panel():
    class Response:
        def __init__(self):
            self.done = False
            self.defer_calls = []

        def is_done(self):
            return self.done

        async def defer(self, **kwargs):
            self.defer_calls.append(kwargs)
            self.done = True

    async def scenario():
        profile = {
            "grams": 500,
            "level": 1,
            "xp": 0,
            "plants": [],
            "items": {},
            "flower_stash": {},
            "concentrates": {},
        }
        response = Response()
        interaction = SimpleNamespace(
            response=response,
            message=SimpleNamespace(edit=AsyncMock()),
        )
        cog = SimpleNamespace(
            state=AsyncMock(return_value=(scope(), profile, {})),
            build_embed=lambda *_args, **_kwargs: "embed",
        )
        view = GameHubView(cog, 42, 123)
        owned = SimpleNamespace(edit=AsyncMock(return_value=None))
        view.message = owned

        await view.refresh(interaction)

        assert response.defer_calls == [{}]
        cog.state.assert_awaited_once_with(123, 42)
        owned.edit.assert_awaited_once()

    asyncio.run(scenario())


def test_hub_shop_defers_before_profile_load_when_it_owns_response():
    class Response:
        def __init__(self):
            self.done = False
            self.defer_calls = []

        def is_done(self):
            return self.done

        async def defer(self, **kwargs):
            self.defer_calls.append(kwargs)
            self.done = True

    async def scenario():
        response = Response()
        interaction = SimpleNamespace(
            response=response,
            edit_original_response=AsyncMock(
                return_value=SimpleNamespace(edit=AsyncMock())
            ),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        profile = {"grams": 500, "level": 1, "items": {}}
        economy = SimpleNamespace(
            _profile_for=AsyncMock(),
            build_shop_embed=lambda *_args, **_kwargs: "shop-embed",
        )

        async def profile_for(guild_id, user_id):
            assert response.done is True
            assert (guild_id, user_id) == (123, 42)
            return scope(), profile

        economy._profile_for = profile_for
        bot = SimpleNamespace(get_cog=lambda name: economy if name == "Economy" else None)
        view = GameHubView(SimpleNamespace(bot=bot), 42, 123)

        await view.open_shop(interaction, category="seeds")

        assert response.defer_calls == [{"ephemeral": True, "thinking": True}]
        interaction.edit_original_response.assert_awaited_once()
        interaction.followup.send.assert_not_awaited()

    asyncio.run(scenario())


def test_hub_shop_uses_followup_when_next_move_already_acknowledged():
    class Response:
        def is_done(self):
            return True

    async def scenario():
        sent_message = SimpleNamespace(edit=AsyncMock())
        interaction = SimpleNamespace(
            response=Response(),
            followup=SimpleNamespace(
                send=AsyncMock(return_value=sent_message)
            ),
        )
        profile = {"grams": 500, "level": 1, "items": {}}
        economy = SimpleNamespace(
            _profile_for=AsyncMock(return_value=(scope(), profile)),
            build_shop_embed=lambda *_args, **_kwargs: "shop-embed",
        )
        bot = SimpleNamespace(get_cog=lambda name: economy if name == "Economy" else None)
        view = GameHubView(SimpleNamespace(bot=bot), 42, 123)

        await view.open_shop(interaction, category="seeds")

        interaction.followup.send.assert_awaited_once()
        kwargs = interaction.followup.send.await_args.kwargs
        assert kwargs["ephemeral"] is True
        assert kwargs["wait"] is True

    asyncio.run(scenario())


def test_next_move_acknowledges_before_state_access():
    class StopAfterOrderingCheck(RuntimeError):
        pass

    class Response:
        def __init__(self):
            self.done = False
            self.defer_count = 0

        def is_done(self):
            return self.done

        async def defer(self, **_kwargs):
            self.defer_count += 1
            self.done = True

    async def scenario():
        response = Response()
        interaction = SimpleNamespace(response=response)
        view = GameHubView(SimpleNamespace(), 42, 123)

        async def state():
            assert response.done is True
            raise StopAfterOrderingCheck

        view.state = state
        try:
            await view.perform_next_move(interaction)
        except StopAfterOrderingCheck:
            pass
        else:
            raise AssertionError("state ordering sentinel was not reached")

        assert response.defer_count == 1

    asyncio.run(scenario())


def test_run_command_skips_second_defer_for_preacknowledged_component(monkeypatch):
    # These three pin the framework FALLBACK dispatch; "help" itself is
    # a registry action now, so empty the registry to reach the fallback.
    monkeypatch.setattr(game_hub_module, "PANEL_ACTIONS", {})
    class Response:
        def is_done(self):
            return True

        async def defer(self, **_kwargs):
            raise AssertionError("run_command must not acknowledge twice")

    class ProbeCog(commands.Cog):
        @commands.hybrid_command(name="help")
        async def help_command(self, ctx):
            await ctx.send("ok")

    async def scenario():
        bot = commands.Bot(
            command_prefix="!",
            intents=discord.Intents.none(),
            help_command=None,
        )
        probe = ProbeCog()
        await bot.add_cog(probe)
        interaction = SimpleNamespace(
            response=Response(),
            user=SimpleNamespace(id=42),
            guild=SimpleNamespace(id=123),
            guild_id=123,
            channel=SimpleNamespace(id=456),
            message=None,
            created_at=datetime.datetime.now(datetime.timezone.utc),
            followup=SimpleNamespace(
                send=AsyncMock(return_value=SimpleNamespace())
            ),
            client=bot,
        )
        hub = GameHub(bot)
        view = GameHubView(hub, 42, 123)
        view.refresh_original = AsyncMock()

        await view.run_command(interaction, "help")

        interaction.followup.send.assert_awaited_once()
        view.refresh_original.assert_awaited_once_with(interaction)

    asyncio.run(scenario())


def test_hub_command_failure_acknowledges_and_reports_even_when_error_channel_fails(monkeypatch):
    # These three pin the framework FALLBACK dispatch; "help" itself is
    # a registry action now, so empty the registry to reach the fallback.
    monkeypatch.setattr(game_hub_module, "PANEL_ACTIONS", {})
    class ProbeCog(commands.Cog):
        @commands.hybrid_command(name="help")
        async def help_command(self, _ctx):
            raise RuntimeError("simulated game failure")

    class Response:
        def __init__(self, *, acknowledged):
            self.done = acknowledged
            self.defer_calls = 0

        def is_done(self):
            return self.done

        async def defer(self, **kwargs):
            assert not self.done
            assert kwargs == {"ephemeral": True, "thinking": True}
            self.defer_calls += 1
            self.done = True

    async def scenario():
        bot = commands.Bot(
            command_prefix="!",
            intents=discord.Intents.none(),
            help_command=None,
        )
        await bot.add_cog(ProbeCog())
        view = GameHubView(GameHub(bot), 42, 123)
        view.refresh_original = AsyncMock()

        for acknowledged in (False, True):
            response = Response(acknowledged=acknowledged)
            calls = []
            async def send_feedback(message, *, ephemeral):
                assert response.done is True
                assert ephemeral is True
                calls.append(("feedback", message))

            async def report_failure(**metadata):
                assert response.done is True
                assert calls and calls[0][0] == "feedback"
                calls.append(("report", metadata))
                raise RuntimeError("error channel temporarily unavailable")

            bot.report_command_error = report_failure
            interaction = SimpleNamespace(
                user=SimpleNamespace(id=42),
                guild=SimpleNamespace(id=123),
                guild_id=123,
                channel=SimpleNamespace(id=456),
                message=None,
                created_at=datetime.datetime.now(datetime.timezone.utc),
                response=response,
                followup=SimpleNamespace(send=send_feedback),
                client=bot,
            )

            await view.run_command(interaction, "help")

            assert response.defer_calls == (0 if acknowledged else 1)
            assert len(calls) == 2
            assert "panel action failed" in calls[0][1]
            assert calls[1][1] == {
                "guild_id": 123,
                "title": "Game Hub action interaction failure",
                "description": (
                    "surface=Game Hub action control=/help guild=123 "
                    "user=42 error_type=RuntimeError"
                ),
            }
        view.refresh_original.assert_not_awaited()
        await bot.close()

    asyncio.run(scenario())


def test_unavailable_hub_actions_respect_initial_or_acknowledged_response():
    class Response:
        def __init__(self, *, acknowledged):
            self.done = acknowledged
            self.messages = []

        def is_done(self):
            return self.done

        async def send_message(self, content, *, ephemeral):
            assert not self.done, "Cannot send a second initial response"
            self.done = True
            self.messages.append((content, ephemeral))

        async def defer(self, **_kwargs):
            raise AssertionError("Unavailable commands must not be dispatched")

    async def scenario():
        looked_up = []

        def get_command(name):
            looked_up.append(name)
            return None

        hub = GameHubView(
            SimpleNamespace(
                bot=SimpleNamespace(
                    get_command=get_command,
                    # "plant" dispatches through the panel registry now;
                    # a missing cog must produce the same denial.
                    get_cog=lambda _name: None,
                )
            ),
            42,
            123,
        )
        for acknowledged in (False, True):
            for name, expected in (
                ("plant", "⚠️ /plant is temporarily unavailable."),
                ("wipeuser", "❌ That action is not available from the game panel."),
            ):
                response = Response(acknowledged=acknowledged)
                followup = SimpleNamespace(send=AsyncMock())
                interaction = SimpleNamespace(response=response, followup=followup)

                await hub.run_command(interaction, name)

                if acknowledged:
                    assert response.messages == []
                    followup.send.assert_awaited_once_with(expected, ephemeral=True)
                else:
                    assert response.messages == [(expected, True)]
                    followup.send.assert_not_awaited()

        # Disallowed/admin commands never reach the command lookup, and
        # "plant" — converted to the panel registry — is denied by the
        # registry path (missing cog) without touching it either.
        assert looked_up == []

    asyncio.run(scenario())


def test_grow_page_uses_stable_ready_at_after_weather_changes(monkeypatch):
    monkeypatch.setattr("game_hub.time.time", lambda: 1200.0)
    cog = GameHub(SimpleNamespace())
    profile = {
        "grams": 500,
        "level": 1,
        "xp": 0,
        "plants": [
            {
                "strain": "schwag",
                "planted_at": 1000.0,
                "ready_at": 1150.0,
            }
        ],
        "items": {},
        "flower_stash": {},
        "concentrates": {},
    }

    sunny = cog.build_embed(
        scope(),
        profile,
        {"weather": "420 Day 🍁"},
        page="grow",
    )
    misty = cog.build_embed(
        scope(),
        profile,
        {"weather": "Misty 🌫️"},
        page="grow",
    )

    assert "1 plants (1 ready)" in sunny.description
    assert "1 plants (1 ready)" in misty.description
    assert "✅ READY" in sunny.fields[0].value
    assert "✅ READY" in misty.fields[0].value


def test_home_page_recommends_real_next_move_without_requiring_command_memory(monkeypatch):
    monkeypatch.setattr("game_hub.time.time", lambda: 1000.0)
    cog = GameHub(SimpleNamespace())
    profile = {
        "grams": 500,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
        "flower_stash": {},
        "concentrates": {},
        "unlocked_strains": ["schwag"],
    }

    embed = cog.build_embed(scope(), profile, {}, page="home")

    assert "Recommended Next Move" in embed.fields[0].name
    assert "Play from this panel" in embed.fields[-1].name
    assert "only command" in embed.fields[-1].value



def _button(view, label):
    return next(
        item
        for item in view.children
        if getattr(item, "label", None) == label
    )


def test_hub_allowlist_includes_only_needed_direct_nested_player_actions():
    assert "steal" in SAFE_HUB_COMMANDS
    assert {
        "crew create",
        "crew join",
        "crew leave",
        "crew info",
        "crew deposit",
    "crew withdraw",
        "crew war",
    } <= SAFE_HUB_COMMANDS


def test_grow_inventory_and_lab_buttons_disable_when_action_has_no_work(monkeypatch):
    monkeypatch.setattr("game_hub.time.time", lambda: 1_000.0)
    profile = {
        "grams": 500,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
        "flower_stash": {},
        "processing_queue": [],
    }

    grow = GameHubView(SimpleNamespace(), 42, 123, page="grow")
    grow.rebuild(scope(), profile, {})
    assert _button(grow, "Harvest Ready").disabled is True

    inventory = GameHubView(SimpleNamespace(), 42, 123, page="inventory")
    inventory.rebuild(scope(), profile, {})
    assert _button(inventory, "Sell All Flower").disabled is True
    assert _button(inventory, "Collect Lab").disabled is True

    lab = GameHubView(SimpleNamespace(), 42, 123, page="lab")
    lab.rebuild(scope(), profile, {})
    assert any(isinstance(item, HubConcentrateSelect) for item in lab.children)
    assert _button(lab, "Start Batch").disabled is True

    profile["plants"] = [
        {"strain": "schwag", "planted_at": 0.0, "ready_at": 500.0}
    ]
    profile["flower_stash"] = {"schwag": 10}
    profile["processing_queue"] = [{"finish_time": 900.0, "amount": 1, "type": "hash"}]
    grow.rebuild(scope(), profile, {})
    inventory.rebuild(scope(), profile, {})
    assert _button(grow, "Harvest Ready").disabled is False
    assert _button(inventory, "Sell All Flower").disabled is False
    assert _button(inventory, "Collect Lab").disabled is False

    lab.selected_concentrate = next(iter(CONCENTRATE_TYPES))
    lab.rebuild(scope(), profile, {})
    assert _button(lab, "Start Batch").disabled is False
    assert _button(lab, "Collect Ready").disabled is False


def test_grow_page_bulk_quantity_tracks_selected_seed_and_available_pots():
    profile = {
        "grams": 500,
        "level": 50,
        "xp": 0,
        "plants": [],
        "items": {"white widow seed": 17},
        "max_pots": 20,
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="grow")
    view.selected_seed = "white widow"
    view.rebuild(scope(), profile, {})

    quantity = next(
        item
        for item in view.children
        if isinstance(item, HubPlantQuantitySelect)
    )
    values = [option.value for option in quantity.options]
    labels = [option.label for option in quantity.options]

    assert values == ["1", "5", "10", "17"]
    assert labels[-1] == "17 • Max Available"
    assert quantity.disabled is False
    assert view.selected_plant_quantity == "1"
    assert _button(view, "Plant Selected").disabled is False

    profile["plants"] = [
        {"strain": "schwag", "planted_at": 0.0, "ready_at": 1_000.0}
        for _ in range(18)
    ]
    view.rebuild(scope(), profile, {})

    quantity = next(
        item
        for item in view.children
        if isinstance(item, HubPlantQuantitySelect)
    )
    assert [option.value for option in quantity.options] == ["1", "2"]
    assert quantity.options[-1].label == "2 • Max Available"


def test_grow_page_shows_legacy_inventory_seeds_accepted_by_plant_command():
    # Legacy profiles can still have only the pre-items inventory list.
    # The database manager migrates that list into items at load time.
    profile = {
        "grams": 500,
        "level": 1,
        "xp": 0,
        "plants": [],
        "inventory": ["schwag seed", "schwag seed", "mexican brick seed"],
        "max_pots": 3,
    }
    normalize_profile_inventory(profile)
    view = GameHubView(SimpleNamespace(), 42, 123, page="grow")
    view.selected_seed = "schwag"
    view.rebuild(scope(), profile, {})

    seed_select = next(
        item for item in view.children if item.__class__.__name__ == "HubSeedSelect"
    )
    owned = {option.value: option.description for option in seed_select.options}
    assert owned["schwag"] == "2 seed(s) owned"
    assert owned["mexican brick"] == "1 seed(s) owned"

    quantity = next(
        item for item in view.children if isinstance(item, HubPlantQuantitySelect)
    )
    assert [option.value for option in quantity.options] == ["1", "2"]
    assert view.selected_seed == "schwag"
    assert _button(view, "Plant Selected").disabled is False
    assert profile["items"]["schwag seed"] == 2



def test_game_hub_plants_legacy_seed_through_real_command_path():
    class MemoryDatabase:
        def __init__(self):
            self.lock = asyncio.Lock()
            self.profile = {
                "grams": 500,
                "level": 1,
                "xp": 0,
                "plants": [],
                "inventory": ["schwag seed", "schwag seed"],
                "max_pots": 3,
                "stats": {},
                "achievements": [],
            }
            self.world = {
                "world_mode_config": {
                    **new_world_mode_config(),
                    "policy": POLICY_SERVER,
                    "configured": True,
                },
                "weather": "Sunny ☀️",
            }
            self.dirty = []

        def scope_lock(self, scope_id):
            return self.lock

        def account_lock(self, user_id):
            return self.lock

        @asynccontextmanager
        async def locked_scopes(self, *scope_ids):
            async with self.lock:
                yield

        async def get_profile(self, scope_id, user_id):
            assert (scope_id, user_id) == (123, 42)
            # Mirror the real manager: legacy lists migrate at load time.
            normalize_profile_inventory(self.profile)
            return self.profile

        async def get_world(self, scope_id):
            assert scope_id == 123
            return self.world

        def mark_profile_dirty(self, scope_id, user_id):
            self.dirty.append((scope_id, user_id))

    class Response:
        def __init__(self):
            self.done = False
            self.deferred = []

        def is_done(self):
            return self.done

        async def defer(self, **kwargs):
            self.done = True
            self.deferred.append(kwargs)

    async def scenario():
        database = MemoryDatabase()
        bot = commands.Bot(
            command_prefix="!",
            intents=discord.Intents.none(),
            help_command=None,
        )
        bot.db = database
        await bot.add_cog(Farming(bot))

        game_hub = GameHub(bot)
        view = GameHubView(game_hub, 42, 123, page="grow")
        view.selected_seed = "schwag"
        # The real manager migrates the legacy list when the profile loads,
        # before any view is built from it.
        normalize_profile_inventory(database.profile)
        view.rebuild(scope(), database.profile, database.world)
        assert _button(view, "Plant Selected").disabled is False

        response = Response()
        followup = SimpleNamespace(
            send=AsyncMock(return_value=SimpleNamespace()),
        )
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42, name="Tester"),
            guild=SimpleNamespace(id=123),
            guild_id=123,
            channel=SimpleNamespace(id=456),
            created_at=datetime.datetime.now(datetime.timezone.utc),
            message=None,
            response=response,
            followup=followup,
            client=bot,
        )
        view.refresh_original = AsyncMock()

        await view.handle_action(interaction, "plant")

        assert response.deferred == [{"ephemeral": True, "thinking": True}]
        assert len(database.profile["plants"]) == 1
        assert database.profile["plants"][0]["strain"] == "schwag"
        assert database.profile["items"].get("schwag seed", 0) == 1
        assert database.dirty == [(123, 42)]
        assert "Planted" in followup.send.await_args.kwargs["content"]
        view.refresh_original.assert_awaited_once_with(interaction)
        await bot.close()

    asyncio.run(scenario())


def test_grow_page_bulk_quantity_caps_at_twenty_five():
    profile = {
        "grams": 500,
        "level": 50,
        "xp": 0,
        "plants": [],
        "items": {"white widow seed": 100},
        "max_pots": 100,
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="grow")
    view.selected_seed = "white widow"
    view.rebuild(scope(), profile, {})

    quantity = next(
        item
        for item in view.children
        if isinstance(item, HubPlantQuantitySelect)
    )
    assert [option.value for option in quantity.options] == ["1", "5", "10", "25"]
    assert quantity.options[-1].label == "25 • Max This Action"


def test_grow_page_resets_bulk_quantity_when_seed_changes():
    class SelectInteraction:
        pass

    async def scenario():
        profile = {
            "grams": 500,
            "level": 50,
            "xp": 0,
            "plants": [],
            "items": {
                "white widow seed": 20,
                "schwag seed": 20,
            },
            "max_pots": 20,
        }
        view = GameHubView(SimpleNamespace(), 42, 123, page="grow")
        view.selected_seed = "white widow"
        view.selected_plant_quantity = "10"
        view.rebuild(scope(), profile, {})

        seed_select = next(
            item
            for item in view.children
            if item.__class__.__name__ == "HubSeedSelect"
        )
        seed_select._values = ["schwag"]
        view.refresh = AsyncMock()

        await seed_select.callback(SelectInteraction())

        assert view.selected_seed == "schwag"
        assert view.selected_plant_quantity == "1"
        view.refresh.assert_awaited_once()

    asyncio.run(scenario())


def test_social_page_changes_from_join_flow_to_member_controls():
    profile = {
        "grams": 100_000,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="social")
    view.rebuild(scope(), profile, {})

    labels = {getattr(item, "label", None) for item in view.children}
    assert "Create Crew" in labels
    assert "Join Crew" in labels
    assert "Crew Info" not in labels

    profile["crew_id"] = "12345"
    view.rebuild(scope(), profile, {})
    labels = {getattr(item, "label", None) for item in view.children}
    assert {"Crew Info", "Deposit", "Leave Crew", "Turf War"} <= labels
    assert "Create Crew" not in labels


def test_crime_page_uses_user_picker_and_only_enables_robbery_after_selection():
    profile = {
        "grams": 500,
        "dirty_cash": 0,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="crime")
    view.rebuild(scope(), profile, {})

    assert any(isinstance(item, HubStealTargetSelect) for item in view.children)
    assert _button(view, "Rob Selected").disabled is True

    view.selected_steal_target = SimpleNamespace(id=77)
    view.rebuild(scope(), profile, {})
    assert _button(view, "Rob Selected").disabled is False


def test_home_page_exposes_next_move_navigation_button():
    profile = {
        "grams": 500,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="home")
    view.rebuild(scope(), profile, {})

    assert _button(view, "Take Me There").disabled is False


def _next_move_scenario(monkeypatch, step_key, command=""):
    """Run perform_next_move with a stubbed recommendation.

    Returns (view, run_command mock) after one press.
    """
    # Patch the exact globals dict perform_next_move reads. Other tests
    # reload the game_hub extension, which can leave several module
    # objects in play; name- and module-based patch targets can land on
    # a copy the imported class never looks at.
    monkeypatch.setitem(
        GameHubView.perform_next_move.__globals__,
        "choose_onboarding_step",
        lambda *_args, **_kwargs: SimpleNamespace(key=step_key, command=command),
    )

    class Response:
        def is_done(self):
            return True

    async def scenario():
        view = GameHubView(SimpleNamespace(), 42, 123, page="home")
        view.state = AsyncMock(return_value=(scope(), {}, {}))
        view.refresh = AsyncMock()
        view.run_command = AsyncMock()
        view.open_shop = AsyncMock()
        await view.perform_next_move(SimpleNamespace(response=Response()))
        return view

    return asyncio.run(scenario())


def test_next_move_navigates_instead_of_executing(monkeypatch):
    destinations = {
        "sell": "inventory",
        "harvest": "grow",
        "collect": "lab",
        "daily": "progress",
        "status": "grow",
    }
    for step_key, expected_page in destinations.items():
        view = _next_move_scenario(monkeypatch, step_key)
        assert view.page == expected_page, step_key
        view.run_command.assert_not_awaited()
        view.refresh.assert_awaited_once()


def test_next_move_plant_preselects_the_recommended_seed(monkeypatch):
    view = _next_move_scenario(
        monkeypatch, "plant", command="/plant strain_name:purple haze"
    )
    assert view.page == "grow"
    assert view.selected_seed == "purple haze"
    view.run_command.assert_not_awaited()


def test_next_move_unknown_step_stays_home(monkeypatch):
    view = _next_move_scenario(monkeypatch, "some_future_step")
    assert view.page == "home"
    view.run_command.assert_not_awaited()



def test_casino_page_uses_game_picker_and_requires_explicit_selection():
    profile = {
        "grams": 5_000,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="casino")
    view.rebuild(scope(), profile, {})

    assert any(isinstance(item, HubCasinoGameSelect) for item in view.children)
    assert _button(view, "Play Selected").disabled is True

    view.selected_casino_game = CASINO_GAMES[0][0]
    view.rebuild(scope(), profile, {})
    assert _button(view, "Play Selected").disabled is False


def test_casino_launcher_allowlist_covers_every_selectable_game():
    assert {key for key, _label, _emoji in CASINO_GAMES} <= SAFE_HUB_COMMANDS



def test_keno_launcher_disambiguates_small_numeric_bets_from_picks():
    assert _keno_bet_token("10") == "$10"
    assert _keno_bet_token("$25") == "$25"
    assert _keno_bet_token("1,000") == "$1000"
    assert _keno_bet_token("1k") == "1k"
    assert _keno_bet_token("half") == "half"
    assert _keno_bet_token("25%") == "25%"





def test_market_page_gates_multiplayer_actions_by_active_scope():
    profile = {
        "grams": 5_000,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
    }
    private_scope = SimpleNamespace(multiplayer=False)

    view = GameHubView(SimpleNamespace(), 42, 123, page="market")
    view.rebuild(private_scope, profile, {})

    for label in ("Browse Auctions", "Place Bid", "List Item", "Leaderboard"):
        assert _button(view, label).disabled is True

    view.rebuild(scope(), profile, {})

    for label in ("Browse Auctions", "Place Bid", "List Item", "Leaderboard"):
        assert _button(view, label).disabled is False


def test_settings_page_exposes_full_player_settings_panels():
    profile = {
        "grams": 500,
        "level": 1,
        "xp": 0,
        "plants": [],
        "items": {},
        "settings": {"notifications": True},
        "profile_signature_privacy": {},
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="settings")
    view.rebuild(scope(), profile, {})

    labels = {getattr(item, "label", None) for item in view.children}
    assert {
        "Notifications",
        "World Mode",
        "Profile & Privacy",
        "Help",
        "Refresh",
        "Close",
    } <= labels


def test_representative_hub_actions_route_to_authoritative_commands():
    async def scenario():
        interaction = SimpleNamespace()
        view = GameHubView(SimpleNamespace(), 42, 123)
        view.run_command = AsyncMock()

        view.selected_seed = "schwag"
        view.selected_plant_quantity = "10"
        await view.handle_action(interaction, "plant")
        view.run_command.assert_awaited_once_with(
            interaction,
            "plant",
            count=10,
            strain_name="schwag",
        )

        view.run_command.reset_mock()
        await view.handle_action(interaction, "sell_all")
        view.run_command.assert_awaited_once_with(
            interaction,
            "sell",
            amount="all",
            strain_name=None,
        )

        view.run_command.reset_mock()
        await view.handle_action(interaction, "auction")
        view.run_command.assert_awaited_once_with(interaction, "auction")

        view.run_command.reset_mock()
        await view.handle_action(interaction, "collect")
        view.run_command.assert_awaited_once_with(interaction, "collect")

        view.run_command.reset_mock()
        await view.handle_action(interaction, "heist_loud")
        view.run_command.assert_awaited_once_with(
            interaction,
            "heist",
            mode="solo",
            arg="loud",
        )

        view.run_command.reset_mock()
        await view.handle_action(interaction, "daily")
        view.run_command.assert_awaited_once_with(interaction, "growdaily")

        view.run_command.reset_mock()
        await view.handle_action(interaction, "crew_info")
        view.run_command.assert_awaited_once_with(interaction, "crew info")

        view.run_command.reset_mock()
        await view.handle_action(interaction, "casino")
        view.run_command.assert_awaited_once_with(interaction, "casino")

        view.run_command.reset_mock()
        await view.handle_action(interaction, "profile-settings")
        view.run_command.assert_awaited_once_with(interaction, "profile-settings")

    asyncio.run(scenario())


def test_settings_notifications_action_uses_owned_notification_panel_path():
    async def scenario():
        interaction = SimpleNamespace()
        view = GameHubView(SimpleNamespace(), 42, 123, page="settings")
        view.open_notifications = AsyncMock()

        await view.handle_action(interaction, "notifications")

        view.open_notifications.assert_awaited_once_with(interaction)

    asyncio.run(scenario())


def test_hub_mutation_action_is_single_flight_and_acknowledges_busy_first():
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

    async def scenario():
        profile = {
            "grams": 500,
            "level": 1,
            "xp": 0,
            "plants": [],
            "items": {"schwag seed": 2},
        }
        view = GameHubView(SimpleNamespace(), 42, 123, page="grow")
        view.selected_seed = "schwag"
        view.rebuild(scope(), profile, {})
        view.selected_seed = "schwag"

        entered = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow_handle(interaction, action):
            calls.append(action)
            assert interaction.response.done is True
            working = next(
                item
                for item in view.children
                if getattr(item, "action", None) == "plant"
            )
            assert working.disabled is True
            assert working.label == "Working…"
            entered.set()
            await release.wait()

        view.handle_action = slow_handle

        first = SimpleNamespace(response=Response())
        second = SimpleNamespace(response=Response())

        first_task = asyncio.create_task(view.dispatch_action(first, "plant"))
        await entered.wait()
        await view.dispatch_action(second, "plant")

        assert calls == ["plant"]
        assert len(first.response.edit_calls) == 1
        assert first.response.edit_calls[0]["view"] is view
        assert len(second.response.sent) == 1
        assert "No duplicate action was started" in second.response.sent[0][0]

        release.set()
        await first_task

        plant_button = next(
            item
            for item in view.children
            if getattr(item, "action", None) == "plant"
        )
        assert plant_button.label == "Plant Selected"
        assert plant_button.disabled is False

    asyncio.run(scenario())


def test_game_hub_timeout_disables_visible_controls_and_edits_message():
    class Message:
        def __init__(self):
            self.edits = []

        async def edit(self, **kwargs):
            self.edits.append(kwargs)

    async def scenario():
        profile = {
            "grams": 500,
            "level": 1,
            "xp": 0,
            "plants": [],
            "items": {},
        }
        view = GameHubView(SimpleNamespace(), 42, 123, page="home")
        view.rebuild(scope(), profile, {})
        message = Message()
        view.message = message

        await view.on_timeout()

        assert all(item.disabled for item in view.children)
        assert message.edits == [{"view": view}]

    asyncio.run(scenario())
