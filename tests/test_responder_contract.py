"""End-state contract for the panel conversion.

Gameplay features are panel actions, not framework commands: every
name in the hub allow-list resolves in the panel registry to a plain
function on its cog, and no gameplay cog registers a framework
command for it. The responder remains the one interface those
functions use to talk back — they receive it directly from the
dispatcher now, so the old entry-conversion contract is replaced by
this registry contract.
"""
import inspect

import pytest
from discord.ext import commands

import panel_actions
from hub_shared import SAFE_HUB_COMMANDS


def _cog_classes():
    from ai import AI
    from automation import Automation
    from crime import Crime
    from economy import Economy
    from farming import Farming
    from gambling import Gambling
    from lab import Lab
    from onboarding import Onboarding
    from profile_signatures import ProfileSignatures
    from progression import Progression
    from sesh import Sesh
    from setup import Setup
    from social import Social
    from world_modes import WorldModes

    return (
        AI,
        Automation,
        Crime,
        Economy,
        Farming,
        Gambling,
        Lab,
        Onboarding,
        ProfileSignatures,
        Progression,
        Sesh,
        Setup,
        Social,
        WorldModes,
    )


def test_every_routed_action_is_a_plain_registry_function():
    for name in sorted(SAFE_HUB_COMMANDS):
        action = panel_actions.PANEL_ACTIONS[name]
        assert inspect.isfunction(action.handler), name
        assert not isinstance(action.handler, commands.Command), name
        assert action.handler.__qualname__.split(".")[0] == action.cog_name, name


def test_gameplay_cogs_register_no_framework_commands():
    for cls in _cog_classes():
        leftovers = [
            attr.name
            for attr in vars(cls).values()
            if isinstance(attr, (commands.Command, commands.Group))
        ]
        assert not leftovers, f"{cls.__name__}: {leftovers}"


def test_no_production_module_references_the_deleted_adapter():
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    for path in root.glob("*.py"):
        assert "hub_context" not in path.read_text(encoding="utf-8"), path.name
