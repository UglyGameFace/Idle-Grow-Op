"""Replaced views are stopped (audit D5): when a fresh SignatureSetupView
or ProfileSettingsView takes over a panel message, the old view must stop
(so its timeout can never re-render over the live panel) and the new view
must hold the message reference.

Views are constructed inside the event loop, exactly as in production:
discord.py only creates a view's stopped-future when a loop is running at
construction time, and stop() is a no-op without it."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
from discord.ui.view import ViewStore

from setup_views import SignatureSetupView
from signature_views import ProfileSettingsView


def run(coro):
    return asyncio.run(coro)


def _listen(view, message_id=555):
    """Put a view into the listening state a sent panel is in."""
    ViewStore(MagicMock()).add_view(view, message_id)


def _setup_cog():
    cog = SimpleNamespace()
    cog.get_signature_config = AsyncMock(return_value={})
    cog.build_signature_panel = AsyncMock(return_value=discord.Embed())
    cog.bot = SimpleNamespace(get_cog=lambda _name: None)
    return cog


def _interaction(*, guild_id=123, user_id=42):
    response = MagicMock()
    response.is_done = MagicMock(return_value=True)
    response.send_message = AsyncMock()
    response.edit_message = AsyncMock()
    response.defer = AsyncMock()
    interaction = SimpleNamespace(
        guild=SimpleNamespace(id=guild_id),
        guild_id=guild_id,
        user=SimpleNamespace(id=user_id),
        response=response,
    )
    interaction.edit_original_response = AsyncMock(
        return_value=SimpleNamespace(id=999)
    )
    return interaction


def test_signature_setup_refresh_stops_old_view_and_hands_over_message():
    async def scenario():
        cog = _setup_cog()
        old = SignatureSetupView(cog, 42, 123, {})
        sentinel_message = SimpleNamespace(id=555)
        old.message = sentinel_message
        interaction = _interaction()
        _listen(old)
        await old.refresh(interaction)
        return old, interaction

    old, interaction = run(scenario())

    assert old.is_finished()
    new_view = interaction.response.edit_message.await_args.kwargs["view"]
    assert isinstance(new_view, SignatureSetupView)
    assert new_view is not old
    assert new_view.message is old.message


def test_signature_setup_enable_stops_old_view_and_hands_over_message():
    async def scenario():
        cog = _setup_cog()
        cog.signature_channels = AsyncMock(return_value=[SimpleNamespace(id=1)])
        cog.update_signature_config = AsyncMock()
        old = SignatureSetupView(cog, 42, 123, {})
        old.message = SimpleNamespace(id=555)
        interaction = _interaction()
        interaction.response.is_done = MagicMock(return_value=False)
        _listen(old)
        button = next(
            item
            for item in old.children
            if getattr(item, "label", None) == "Enable Signatures"
        )
        await button.callback(interaction)
        return old, interaction

    old, interaction = run(scenario())

    assert old.is_finished()
    new_view = interaction.edit_original_response.await_args.kwargs["view"]
    assert isinstance(new_view, SignatureSetupView)
    assert new_view.message is interaction.edit_original_response.return_value


def test_profile_settings_refresh_stops_old_view_and_hands_over_message():
    async def scenario():
        new_view = ProfileSettingsView(SimpleNamespace(), 42, 123, {}, {})
        cog = SimpleNamespace()
        cog.build_settings_panel = AsyncMock(
            return_value=(discord.Embed(), new_view)
        )
        old = ProfileSettingsView(cog, 42, 123, {}, {})
        interaction = _interaction()
        _listen(old)
        await old.refresh(interaction)
        return old, new_view, interaction

    old, new_view, interaction = run(scenario())

    assert old.is_finished()
    assert new_view.message is interaction.edit_original_response.return_value
