"""Audit finding D3: modal-originated money actions take the hub lock.

Modal submits call run_command directly, bypassing interaction_check
and the button single-flight lock. _run_panel_action now holds the
per-(guild, owner) action lock for money commands: a submit racing a
held lock is rejected visibly, a normal submit completes under the
lock, and the button dispatch path (which already holds the lock for
the same task) composes without double-acquiring or deadlocking.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import game_hub
from game_hub import GameHubView
from hub_shared import HUB_LOCKED_PANEL_COMMANDS, HUB_SINGLE_FLIGHT_ACTIONS


class _Response:
    def __init__(self):
        self.done = False
        self.messages = []

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.done = True

    async def send_message(self, message, *, ephemeral=False):
        self.messages.append(message)
        self.done = True


def _interaction():
    return SimpleNamespace(
        user=SimpleNamespace(id=42, guild_permissions=None),
        guild=SimpleNamespace(id=123),
        guild_id=123,
        channel=SimpleNamespace(id=456),
        response=_Response(),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _view(handler_calls):
    async def handler(cog, ctx, **kwargs):
        handler_calls.append(kwargs)

    action = SimpleNamespace(
        name="bid",
        cog_name="FakeCog",
        guild_only=False,
        permission=None,
        check=None,
        cooldown=None,
        handler=handler,
    )
    bot = SimpleNamespace(get_cog=lambda name: SimpleNamespace())
    view = GameHubView(SimpleNamespace(bot=bot), 42, 123)
    view.refresh_original = AsyncMock()
    return view, action


def _patched_actions(action):
    return {**game_hub.PANEL_ACTIONS, "bid": action}


def test_modal_money_submit_completes_under_lock(monkeypatch):
    async def scenario():
        calls = []
        view, action = _view(calls)
        monkeypatch.setattr(game_hub, "PANEL_ACTIONS", _patched_actions(action))
        interaction = _interaction()

        await view.run_command(interaction, "bid", auction_id="7", amount=100)

        assert calls == [{"auction_id": "7", "amount": 100}]
        assert not view._action_lock.locked()
        assert view._action_lock_owner is None

    asyncio.run(scenario())


def test_modal_money_submit_rejected_while_lock_held(monkeypatch):
    async def scenario():
        calls = []
        view, action = _view(calls)
        monkeypatch.setattr(game_hub, "PANEL_ACTIONS", _patched_actions(action))
        await view._action_lock.acquire()
        try:
            interaction = _interaction()
            await view.run_command(interaction, "bid", auction_id="7", amount=100)
        finally:
            view._action_lock.release()

        assert calls == []
        # Since the modal-ack fix, the submit is acknowledged (deferred)
        # before the lock check, so the rejection is delivered through
        # the followup instead of as the initial response. The wording
        # and the no-execution guarantee are unchanged.
        assert interaction.response.messages == []
        assert interaction.response.done is True
        interaction.followup.send.assert_awaited_once()
        message = interaction.followup.send.await_args.args[0]
        assert "still finishing" in message
        assert interaction.followup.send.await_args.kwargs["ephemeral"] is True

    asyncio.run(scenario())


def test_button_dispatch_composes_without_deadlock(monkeypatch):
    async def scenario():
        calls = []
        view, action = _view(calls)
        monkeypatch.setattr(game_hub, "PANEL_ACTIONS", _patched_actions(action))
        interaction = _interaction()

        async def button_path():
            # dispatch_action already holds the lock for this task; the
            # run path must recognise that instead of re-acquiring.
            async with view._hold_action_lock():
                await view.run_command(interaction, "bid", auction_id="9", amount=5)

        await asyncio.wait_for(button_path(), timeout=5)
        assert calls == [{"auction_id": "9", "amount": 5}]
        assert not view._action_lock.locked()

    asyncio.run(scenario())


def test_non_money_command_does_not_take_lock(monkeypatch):
    async def scenario():
        calls = []
        view, action = _view(calls)
        action.name = "status"
        monkeypatch.setattr(
            game_hub, "PANEL_ACTIONS", {**game_hub.PANEL_ACTIONS, "status": action}
        )
        await view._action_lock.acquire()
        try:
            interaction = _interaction()
            await view.run_command(interaction, "status")
        finally:
            view._action_lock.release()

        assert calls == [{}]

    asyncio.run(scenario())


def test_locked_command_set_covers_modal_money_commands():
    for name in (
        "bid",
        "auction list",
        "launder",
        "crew deposit",
        "crew withdraw",
        "slots",
        "blackjack",
    ):
        assert name in HUB_LOCKED_PANEL_COMMANDS, name
    assert "sellconc_all" in HUB_SINGLE_FLIGHT_ACTIONS
