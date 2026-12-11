"""World catch-up after downtime (audit D13).

The world used to advance exactly one step per game_cycle visit no
matter how long the bot was down — a week offline was one random-walk
step. A visit now applies the cycles the world missed, computed from
the persisted ``last_cycle_at`` and clamped to 96 steps (24 hours at
the 15-minute cadence). Inside the 12-minute cadence-guard window the
world is owed 0 steps, so the boot-time immediate loop fire still
cannot double-advance a world a scheduled cycle just stepped.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tasks import Tasks

NOW = 1_800_000_000.0  # fixed reference instant for deterministic cases
INTERVAL = 15 * 60


def _world(last_cycle=None):
    world = {"market_multiplier": 1.0, "strain_prices": {}, "district": {}}
    if last_cycle is not None:
        world["last_cycle_at"] = last_cycle
    return world


@pytest.fixture
def step_calls(monkeypatch):
    """Record the virtual time of every world step instead of running it."""
    calls = []
    monkeypatch.setattr(
        Tasks, "_advance_world_step", lambda world, now: calls.append(now)
    )
    return calls


def test_fifteen_minutes_elapsed_advances_exactly_one_step(step_calls):
    world = _world(NOW - INTERVAL)
    assert Tasks._advance_world(world, now=NOW) is True
    assert step_calls == [NOW]
    assert world["last_cycle_at"] == NOW


def test_two_hours_elapsed_advances_eight_steps(step_calls):
    world = _world(NOW - 2 * 60 * 60)
    assert Tasks._advance_world(world, now=NOW) is True
    assert len(step_calls) == 8
    # Intermediate steps run at their virtual cycle times; the final
    # step runs at the real now.
    assert step_calls[0] == NOW - 2 * 60 * 60 + INTERVAL
    assert step_calls[-1] == NOW
    assert step_calls == sorted(step_calls)
    assert world["last_cycle_at"] == NOW


def test_seven_days_elapsed_is_capped_at_ninety_six_steps(step_calls):
    world = _world(NOW - 7 * 24 * 60 * 60)
    assert Tasks._advance_world(world, now=NOW) is True
    assert len(step_calls) == 96
    assert world["last_cycle_at"] == NOW


def test_world_without_a_stamp_advances_once_and_initialises_it(step_calls):
    world = _world()
    assert "last_cycle_at" not in world
    assert Tasks._advance_world(world, now=NOW) is True
    assert step_calls == [NOW]
    assert world["last_cycle_at"] == NOW


def test_future_stamp_advances_once_and_repairs_the_stamp(step_calls):
    world = _world(NOW + 60 * 60)  # clock skew / corrupt stamp
    assert Tasks._advance_world(world, now=NOW) is True
    assert step_calls == [NOW]
    assert world["last_cycle_at"] == NOW


def test_visit_inside_the_guard_window_is_a_no_op(step_calls):
    world = _world(NOW - 2 * 60)  # advanced two minutes ago
    snapshot = dict(world)
    assert Tasks._advance_world(world, now=NOW) is False
    assert step_calls == []
    assert world == snapshot  # no step, and the stamp is not refreshed


def test_no_double_advance_within_one_interval(step_calls):
    world = _world(NOW - INTERVAL)
    assert Tasks._advance_world(world, now=NOW) is True
    # The boot-time immediate fire, one minute after the scheduled one:
    assert Tasks._advance_world(world, now=NOW + 60) is False
    assert len(step_calls) == 1


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        (2 * 60, 0),  # inside the guard window
        (12 * 60, 1),  # guard window boundary: the first step is owed
        (15 * 60, 1),
        (2 * 60 * 60, 8),
        (24 * 60 * 60, 96),
        (7 * 24 * 60 * 60, 96),  # the cap, never more
    ],
)
def test_catch_up_step_counts(elapsed, expected):
    assert Tasks._catch_up_steps(NOW - elapsed, NOW) == expected


def test_catch_up_marks_world_dirty_once_per_visit():
    """A 96-step catch-up persists in one write, not one per step."""
    world = _world(time.time() - 7 * 24 * 60 * 60)
    dirty_calls = []

    class _Db:
        def scope_lock(self, scope_id):
            @asynccontextmanager
            async def _lock():
                yield

            return _lock()

        async def get_world(self, scope_id):
            return world

        def mark_world_dirty(self, scope_id):
            dirty_calls.append(scope_id)

    economy = SimpleNamespace(
        _settle_expired_auctions=AsyncMock(return_value=False)
    )
    bot = SimpleNamespace(db=_Db())
    bot.get_cog = lambda name: economy
    cog = Tasks(bot)
    cog._send_world_announcement = AsyncMock()
    guild = SimpleNamespace(id=123)

    asyncio.run(cog._run_game_cycle_for([guild]))

    assert dirty_calls == [123]
    assert world["last_cycle_at"] > time.time() - 60
