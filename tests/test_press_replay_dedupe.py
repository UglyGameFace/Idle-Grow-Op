"""Audit finding D19: press-replay dedupe for mutating panel actions.

Discord can re-deliver a component interaction (gateway resume,
client retry). Mutating panel actions claim their interaction id at
the shared run path; a second delivery of the same id is acknowledged
without re-executing. Navigation never passes through that path and
is never deduped.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import game_hub
from game_hub import (
    INTERACTION_DEDUPE_MAX_ENTRIES,
    GameHub,
    GameHubView,
)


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


def _interaction(interaction_id):
    return SimpleNamespace(
        id=interaction_id,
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
    cog = GameHub(bot)
    view = GameHubView(cog, 42, 123)
    view.refresh_original = AsyncMock()
    return view, action


def _patched_actions(action):
    return {**game_hub.PANEL_ACTIONS, "bid": action}


def test_same_interaction_id_executes_the_action_once(monkeypatch):
    async def scenario():
        calls = []
        view, action = _view(calls)
        monkeypatch.setattr(game_hub, "PANEL_ACTIONS", _patched_actions(action))

        await view.run_command(_interaction(9001), "bid", auction_id="7", amount=100)
        replay = _interaction(9001)
        await view.run_command(replay, "bid", auction_id="7", amount=100)

        assert calls == [{"auction_id": "7", "amount": 100}]
        assert any("already handled" in m for m in replay.response.messages)

    asyncio.run(scenario())


def test_different_interaction_ids_both_execute(monkeypatch):
    async def scenario():
        calls = []
        view, action = _view(calls)
        monkeypatch.setattr(game_hub, "PANEL_ACTIONS", _patched_actions(action))

        await view.run_command(_interaction(9001), "bid", auction_id="7", amount=100)
        await view.run_command(_interaction(9002), "bid", auction_id="7", amount=100)

        assert len(calls) == 2

    asyncio.run(scenario())


def test_navigation_is_never_deduped():
    async def scenario():
        view, _action = _view([])
        view.refresh = AsyncMock()
        interaction = _interaction(9001)

        await view.handle_action(interaction, "refresh")
        await view.handle_action(interaction, "refresh")

        assert view.refresh.await_count == 2

    asyncio.run(scenario())


def test_claim_window_expires():
    cog = GameHub(SimpleNamespace())
    assert cog.claim_interaction(7, now=1000.0) is True
    assert cog.claim_interaction(7, now=1060.0) is False
    assert cog.claim_interaction(7, now=1000.0 + 121.0) is True


def test_claim_registry_stays_bounded_under_flood():
    cog = GameHub(SimpleNamespace())
    total = INTERACTION_DEDUPE_MAX_ENTRIES + 100
    for interaction_id in range(total):
        assert cog.claim_interaction(interaction_id, now=2000.0 + interaction_id * 0.01)
    assert len(cog._claimed_interactions) == INTERACTION_DEDUPE_MAX_ENTRIES
    # The oldest claims were evicted first, so an early id can be
    # claimed again while a recent one is still recognised as a replay.
    assert cog.claim_interaction(0, now=2000.0 + total * 0.01) is True
    assert cog.claim_interaction(total - 1, now=2000.0 + total * 0.01) is False
