"""View timeout handlers (audit D6): the five views that used to expire
invisibly now disable their components and edit the panel message when
they time out, following the ShopView pattern."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from signature_views import ProfileOwnerView, ProfileSettingsView
from world_modes import (
    ConfirmWorldPolicyView,
    PlayerWorldModeView,
    ServerWorldModeView,
)


def run(coro):
    return asyncio.run(coro)


def _message():
    return SimpleNamespace(edit=AsyncMock())


def _check(view):
    async def scenario():
        message = _message()
        view.message = message
        assert view.children, "test view must have components to disable"
        await view.on_timeout()
        assert all(child.disabled for child in view.children)
        message.edit.assert_awaited_once_with(view=view)

    run(scenario())


def test_profile_owner_view_timeout_disables_and_edits():
    async def scenario():
        return ProfileOwnerView(SimpleNamespace(), 42, 123, [])

    _check(run(scenario()))


def test_profile_settings_view_timeout_disables_and_edits():
    async def scenario():
        return ProfileSettingsView(SimpleNamespace(), 42, 123, {}, {})

    _check(run(scenario()))


def test_player_world_mode_view_timeout_disables_and_edits():
    async def scenario():
        return PlayerWorldModeView(SimpleNamespace(), 42, 123)

    _check(run(scenario()))


def test_confirm_world_policy_view_timeout_disables_and_edits():
    async def scenario():
        return ConfirmWorldPolicyView(SimpleNamespace(), 42, 123, "solo")

    _check(run(scenario()))


def test_server_world_mode_view_timeout_disables_and_edits():
    async def scenario():
        return ServerWorldModeView(SimpleNamespace(), 42, 123)

    _check(run(scenario()))


def test_timeout_without_message_is_quiet():
    async def scenario():
        view = ServerWorldModeView(SimpleNamespace(), 42, 123)
        assert view.message is None
        await view.on_timeout()
        assert all(child.disabled for child in view.children)

    run(scenario())
