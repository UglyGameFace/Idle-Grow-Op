"""Audit finding D18: a raced second settle must answer the player.

Hit/Stand defer first, then _settle early-returned silently when the
hand had already ended, leaving the losing click on "thinking…"
forever. The already-ended path now sends a visible note; the escrow
still settles exactly once and balances do not move.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import gambling as gambling_module
from casino_contracts import CASINO_ESCROW_KEY, make_blackjack_escrow
from gambling import BlackjackView, Gambling


class _MemoryDatabase:
    def __init__(self, profile):
        self.lock = asyncio.Lock()
        self.profile = profile
        self.dirty_profiles = set()

    def scope_lock(self, scope_id):
        return self.lock

    async def get_profile(self, scope_id, user_id):
        return self.profile

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty_profiles.add((int(scope_id), int(user_id)))


def _view(profile):
    db = _MemoryDatabase(profile)
    cog = Gambling(SimpleNamespace(db=db))
    return BlackjackView(
        cog,
        SimpleNamespace(),
        123,
        42,
        200,
        [2, 3, 4],
        [10, 7],
        [9, 8],
    )


def _interaction():
    return SimpleNamespace(followup=SimpleNamespace(send=AsyncMock()))


def test_second_settle_answers_and_does_not_move_money(monkeypatch):
    async def scenario():
        profile = {
            "grams": 800,
            CASINO_ESCROW_KEY: make_blackjack_escrow(200, now=100.0),
            "stats": {},
            "achievements": [],
            "level": 1,
            "xp": 0,
        }
        view = _view(profile)
        monkeypatch.setattr(gambling_module.time, "time", lambda: 150.0)

        first = _interaction()
        await view._settle("win", payout=400, interaction=first)
        assert view.ended is True
        assert profile["grams"] == 1_200
        first.followup.send.assert_not_awaited()

        second = _interaction()
        await view._settle("win", payout=400, interaction=second)

        second.followup.send.assert_awaited_once()
        message = second.followup.send.await_args.args[0]
        assert "already settled" in message
        assert profile["grams"] == 1_200
        assert CASINO_ESCROW_KEY not in profile

    asyncio.run(scenario())


def test_second_settle_without_interaction_stays_silent(monkeypatch):
    async def scenario():
        profile = {
            "grams": 800,
            CASINO_ESCROW_KEY: make_blackjack_escrow(200, now=100.0),
            "stats": {},
            "achievements": [],
            "level": 1,
            "xp": 0,
        }
        view = _view(profile)
        monkeypatch.setattr(gambling_module.time, "time", lambda: 150.0)

        await view._settle("tie", timeout_refund=True)
        # Timeout path re-entering after settlement: no interaction to
        # answer, no error, no balance change.
        await view._settle("tie", timeout_refund=True)
        assert profile["grams"] == 1_000

    asyncio.run(scenario())
