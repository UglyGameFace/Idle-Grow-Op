"""Panel action registry foundation (conversion program, slice 1).

Pins the registry's own machinery before any feature converts:
the cooldown guard's window semantics, the registry contract against
the hub allow-list, and registry-first dispatch in run_command —
including cooldown denial, guild-only denial, and the reset hook a
handler can call through its responder.
"""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(__file__).rsplit("/tests/", 1)[0])

import panel_actions  # noqa: E402
from game_hub import GameHubView  # noqa: E402
from hub_shared import SAFE_HUB_COMMANDS  # noqa: E402
from panel_actions import (  # noqa: E402
    BUCKET_GUILD,
    BUCKET_USER,
    ActionOnCooldown,
    CooldownGuard,
    CooldownSpec,
    panel_action,
)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_guard_enforces_rate_within_window():
    guard = CooldownGuard(clock=FakeClock())
    spec = CooldownSpec(rate=2, per=60)
    ids = {"user_id": 1, "guild_id": 9, "channel_id": 3}
    guard.acquire("x", spec, **ids)
    guard.acquire("x", spec, **ids)
    with pytest.raises(ActionOnCooldown) as caught:
        guard.acquire("x", spec, **ids)
    assert 0 < caught.value.retry_after <= 60


def test_guard_window_resets_all_tokens_at_once():
    clock = FakeClock()
    guard = CooldownGuard(clock=clock)
    spec = CooldownSpec(rate=1, per=30)
    ids = {"user_id": 1, "guild_id": 9, "channel_id": 3}
    guard.acquire("x", spec, **ids)
    clock.now += 29
    with pytest.raises(ActionOnCooldown):
        guard.acquire("x", spec, **ids)
    clock.now += 1
    guard.acquire("x", spec, **ids)


def test_guard_buckets_are_isolated_as_declared():
    guard = CooldownGuard(clock=FakeClock())
    user_spec = CooldownSpec(rate=1, per=60, bucket=BUCKET_USER)
    guard.acquire("x", user_spec, user_id=1, guild_id=9, channel_id=3)
    guard.acquire("x", user_spec, user_id=2, guild_id=9, channel_id=3)
    guild_spec = CooldownSpec(rate=1, per=60, bucket=BUCKET_GUILD)
    guard.acquire("y", guild_spec, user_id=1, guild_id=9, channel_id=3)
    with pytest.raises(ActionOnCooldown):
        guard.acquire("y", guild_spec, user_id=2, guild_id=9, channel_id=3)
    guard.acquire("y", guild_spec, user_id=2, guild_id=10, channel_id=3)


def test_guard_reset_refunds_the_bucket():
    guard = CooldownGuard(clock=FakeClock())
    spec = CooldownSpec(rate=1, per=300)
    ids = {"user_id": 1, "guild_id": 9, "channel_id": 3}
    guard.acquire("steal", spec, **ids)
    guard.reset("steal", spec, **ids)
    guard.acquire("steal", spec, **ids)


def test_registry_names_stay_inside_the_hub_allowlist():
    assert set(panel_actions.PANEL_ACTIONS) <= set(SAFE_HUB_COMMANDS)


def _hub_with_action(name, action, cog):
    panel_actions.PANEL_ACTIONS[name] = action
    bot = SimpleNamespace(
        get_cog=lambda cog_name: cog if cog_name == action.cog_name else None,
        get_command=lambda _name: None,  # framework path would say unavailable
    )
    view = GameHubView(SimpleNamespace(bot=bot), 42, 123)
    view.refresh_original = AsyncMock()
    return view


def _interaction(*, guild=True, user_id=42):
    return SimpleNamespace(
        response=SimpleNamespace(
            is_done=lambda: True,
            send_message=AsyncMock(),
            defer=AsyncMock(),
        ),
        followup=SimpleNamespace(send=AsyncMock()),
        user=SimpleNamespace(id=user_id, guild_permissions=None),
        guild=SimpleNamespace(id=123) if guild else None,
        channel=SimpleNamespace(id=555),
    )


@pytest.fixture(autouse=True)
def _clean_registry():
    had_sell = "sell" in panel_actions.PANEL_ACTIONS
    prior_sell = panel_actions.PANEL_ACTIONS.get("sell")
    yield
    if had_sell:
        panel_actions.PANEL_ACTIONS["sell"] = prior_sell
    else:
        panel_actions.PANEL_ACTIONS.pop("sell", None)
    panel_actions.GUARD._windows.clear()


def test_registry_dispatch_wins_over_framework_fallback():
    async def scenario():
        calls = []

        async def handler(cog, ctx, **kwargs):
            calls.append((cog, kwargs))

        action = panel_actions.PanelAction("sell", "FakeCog", handler)
        view = _hub_with_action("sell", action, SimpleNamespace(tag="cog"))
        await view.run_command(_interaction(), "sell", amount="all")
        return calls

    calls = asyncio.run(scenario())
    assert len(calls) == 1 and calls[0][1] == {"amount": "all"}


def test_registry_dispatch_enforces_cooldown_and_reset():
    async def scenario():
        calls = []

        async def handler(cog, ctx, **kwargs):
            calls.append(1)
            ctx.reset_cooldown()

        action = panel_actions.PanelAction(
            "sell",
            "FakeCog",
            handler,
            cooldown=CooldownSpec(rate=1, per=300),
        )
        view = _hub_with_action("sell", action, SimpleNamespace())
        interaction = _interaction()
        await view.run_command(interaction, "sell")
        await view.run_command(interaction, "sell")  # reset by handler: allowed
        assert len(calls) == 2

        async def quiet_handler(cog, ctx, **kwargs):
            calls.append(1)

        action.handler = quiet_handler
        panel_actions.GUARD._windows.clear()
        await view.run_command(_interaction(), "sell")  # consumes the token
        assert len(calls) == 3
        blocked = _interaction()
        await view.run_command(blocked, "sell")
        assert len(calls) == 3  # this one hit the cooldown
        sent = blocked.followup.send.await_args
        assert "Try again in" in sent.args[0]

    asyncio.run(scenario())


def test_registry_dispatch_guild_only_denial():
    async def scenario():
        async def handler(cog, ctx, **kwargs):
            raise AssertionError("must not run in DMs")

        action = panel_actions.PanelAction(
            "sell", "FakeCog", handler, guild_only=True
        )
        view = _hub_with_action("sell", action, SimpleNamespace())
        interaction = _interaction(guild=False)
        await view.run_command(interaction, "sell")
        sent = interaction.followup.send.await_args
        assert "cannot use that action here" in sent.args[0]

    asyncio.run(scenario())


def test_panel_action_decorator_registers_and_returns_function():
    async def handler(cog, ctx):
        return None

    decorated = panel_action("sell", cog="FakeCog")(handler)
    assert decorated is handler
    assert panel_actions.PANEL_ACTIONS["sell"].handler is handler


# --- Conversion coverage -------------------------------------------------
# As each cog converts, its routed actions must be registered with the
# registry handler being the very function the framework callback wraps
# (dual registration during the transition), so both dispatch paths run
# identical code.

def _assert_converted(cog_cls, cog_name, names):
    import inspect as _inspect

    for name in names:
        action = panel_actions.PANEL_ACTIONS[name]
        assert action.cog_name == cog_name, name
        assert _inspect.isfunction(action.handler), name
        assert action.handler.__qualname__.split(".")[0] == cog_name, name


def test_farming_and_lab_are_converted():
    from farming import Farming
    from lab import Lab

    _assert_converted(Farming, "Farming", ["plant", "harvest", "status", "strains"])
    _assert_converted(Lab, "Lab", ["process", "collect", "lab"])


def test_economy_is_converted_including_the_auction_group():
    from economy import Economy

    _assert_converted(
        Economy,
        "Economy",
        [
            "market",
            "leaderboard",
            "inventory",
            "sell",
            "sellconc",
            "bid",
            "auction",
            "auction list",
        ],
    )


def test_crime_is_converted_with_matching_cooldown_specs():
    from crime import Crime

    names = ["heist", "steal", "launder", "heat", "heiststats", "topheists"]
    _assert_converted(Crime, "Crime", names)
    # The registry cooldowns carry the exact numbers the framework
    # buckets had (steal 1/300s, launder 1/30s, both per user) — the
    # guard replaced the decorator without re-tuning it.
    steal = panel_actions.PANEL_ACTIONS["steal"].cooldown
    launder = panel_actions.PANEL_ACTIONS["launder"].cooldown
    assert (steal.rate, steal.per, steal.bucket) == (1, 300, panel_actions.BUCKET_USER)
    assert (launder.rate, launder.per, launder.bucket) == (1, 30, panel_actions.BUCKET_USER)


def test_gambling_is_converted():
    from gambling import Gambling

    _assert_converted(
        Gambling,
        "Gambling",
        [
            "casino",
            "casinolb",
            "coinflip",
            "slots",
            "dice",
            "hilo",
            "rps",
            "cups",
            "keno",
            "crash",
            "wheel",
            "blackjack",
            "roulette",
        ],
    )


def test_social_is_converted_including_the_crew_tree():
    from social import Social

    _assert_converted(
        Social,
        "Social",
        [
            "profile",
            "district",
            "crew",
            "crew create",
            "crew join",
            "crew leave",
            "crew info",
            "crew deposit",
            "crew withdraw",
            "crew war",
        ],
    )
    # Crew war's cooldown is per-GUILD (one war per hour per server),
    # carrying the exact numbers its framework bucket had.
    spec = panel_actions.PANEL_ACTIONS["crew war"].cooldown
    assert (spec.rate, spec.per, spec.bucket) == (1, 3600, panel_actions.BUCKET_GUILD)


def test_sesh_starters_are_converted():
    from sesh import Sesh

    _assert_converted(Sesh, "Sesh", ["sesh", "movie", "karaoke"])


def test_progression_onboarding_profile_world_ai_automation_setup_converted():
    from ai import AI
    from automation import Automation
    from onboarding import Onboarding
    from profile_signatures import ProfileSignatures
    from progression import Progression
    from setup import Setup
    from world_modes import WorldModes

    _assert_converted(
        Progression,
        "Progression",
        ["growdaily", "growquests", "growachievements", "prestige", "season", "growlevel"],
    )
    _assert_converted(Onboarding, "Onboarding", ["help"])
    _assert_converted(ProfileSignatures, "ProfileSignatures", ["profile-settings"])
    _assert_converted(WorldModes, "WorldModes", ["world-mode"])
    _assert_converted(AI, "AI", ["chat"])
    _assert_converted(Automation, "Automation", ["automation"])
    _assert_converted(Setup, "Setup", ["setup"])
    # Guild-only framework checks become registry flags.
    for name in ("help", "profile-settings", "world-mode", "setup"):
        assert panel_actions.PANEL_ACTIONS[name].guild_only, name
    # Chat's dynamic cooldown factory ignored its context and always
    # produced Cooldown(1, AI_COOLDOWN_SECONDS) per user — the spec
    # carries exactly that.
    import ai as ai_module

    spec = panel_actions.PANEL_ACTIONS["chat"].cooldown
    assert spec.rate == 1 and spec.per == ai_module.AI_COOLDOWN_SECONDS
    assert spec.bucket == panel_actions.BUCKET_USER


def test_registry_covers_the_whole_hub_allowlist():
    # Importing every gameplay cog must register every routed action:
    # this is the conversion program's completion contract.
    import ai  # noqa: F401
    import automation  # noqa: F401
    import crime  # noqa: F401
    import economy  # noqa: F401
    import farming  # noqa: F401
    import gambling  # noqa: F401
    import lab  # noqa: F401
    import onboarding  # noqa: F401
    import profile_signatures  # noqa: F401
    import progression  # noqa: F401
    import sesh  # noqa: F401
    import setup  # noqa: F401
    import social  # noqa: F401
    import world_modes  # noqa: F401

    assert set(panel_actions.PANEL_ACTIONS) == set(SAFE_HUB_COMMANDS)


def test_registry_dispatch_check_and_permission_denials():
    async def scenario():
        ran = []

        async def handler(cog, ctx, **kwargs):
            ran.append(1)

        # custom check refuses
        action = panel_actions.PanelAction(
            "sell", "FakeCog", handler, check=lambda ctx: False
        )
        view = _hub_with_action("sell", action, SimpleNamespace())
        interaction = _interaction()
        await view.run_command(interaction, "sell")
        assert not ran
        assert "cannot use that action here" in interaction.followup.send.await_args.args[0]

        # permission refuses (the fake user holds no guild permissions)
        action.check = None
        action.permission = "manage_guild"
        interaction = _interaction()
        await view.run_command(interaction, "sell")
        assert not ran
        assert "cannot use that action here" in interaction.followup.send.await_args.args[0]

    asyncio.run(scenario())


def test_registry_dispatch_defers_once_and_reports_handler_failure():
    async def scenario():
        async def handler(cog, ctx, **kwargs):
            raise RuntimeError("boom")

        action = panel_actions.PanelAction("sell", "FakeCog", handler)
        view = _hub_with_action("sell", action, SimpleNamespace())
        interaction = _interaction()
        # Faithful response double: deferring marks the interaction
        # done, as the real InteractionResponse does, so the dispatch
        # path's is_done() guards see the acknowledgement.
        defer_state = {"done": False}

        async def _defer(**_kwargs):
            defer_state["done"] = True

        interaction.response = SimpleNamespace(
            is_done=lambda: defer_state["done"],
            send_message=AsyncMock(),
            defer=AsyncMock(side_effect=_defer),
        )
        reports = []

        async def fake_report(bot, inter, exc, label, *, surface):
            reports.append((type(exc).__name__, surface))

        globals_dict = GameHubView._run_panel_action.__globals__
        original = globals_dict["report_player_ui_error"]
        globals_dict["report_player_ui_error"] = fake_report
        try:
            await view.run_command(interaction, "sell")
        finally:
            globals_dict["report_player_ui_error"] = original
        interaction.response.defer.assert_awaited_once()
        assert reports == [("RuntimeError", "Game Hub action")]

    asyncio.run(scenario())
