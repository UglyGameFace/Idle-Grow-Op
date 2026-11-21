import inspect

import pytest
from discord.ext import commands

# Commands whose callbacks have been converted to enter through
# GameResponder.from_context. This list grows cog by cog; when it covers
# every hub-routed command it must be replaced by SAFE_HUB_COMMANDS itself
# so the contract can never drift from the hub's allow-list.
CONVERTED_COMMANDS = [
    "auction",
    "auction list",
    "bid",
    "blackjack",
    "casino",
    "casinolb",
    "coinflip",
    "collect",
    "crash",
    "cups",
    "dice",
    "harvest",
    "heat",
    "heist",
    "heiststats",
    "hilo",
    "inventory",
    "keno",
    "lab",
    "launder",
    "leaderboard",
    "plant",
    "process",
    "roulette",
    "rps",
    "sell",
    "slots",
    "status",
    "steal",
    "topheists",
    "wheel",
]


def _command_callbacks():
    from crime import Crime
    from economy import Economy
    from farming import Farming
    from gambling import Gambling
    from lab import Lab
    from onboarding import Onboarding
    from profile_signatures import ProfileSignatures
    from progression import Progression
    from social import Social
    from world_modes import WorldModes

    result = {}
    for cls in (
        Crime,
        Economy,
        Farming,
        Gambling,
        Lab,
        Onboarding,
        ProfileSignatures,
        Progression,
        Social,
        WorldModes,
    ):
        for attr in vars(cls).values():
            if isinstance(attr, commands.Group):
                result[attr.name] = attr.callback
                for sub in attr.commands:
                    result[f"{attr.name} {sub.name}"] = sub.callback
            elif isinstance(attr, commands.Command):
                result[attr.name] = attr.callback
    return result


@pytest.mark.parametrize("command_name", CONVERTED_COMMANDS)
def test_routed_callback_enters_through_responder(command_name):
    callbacks = _command_callbacks()
    assert command_name in callbacks, command_name
    source = inspect.getsource(callbacks[command_name])
    assert "GameResponder.from_context(ctx)" in source, command_name


def test_no_production_module_references_the_deleted_adapter():
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "hub_context" not in text, path.name
        assert "HubInteractionContext" not in text, path.name
    assert not (root / "hub_context.py").exists()
