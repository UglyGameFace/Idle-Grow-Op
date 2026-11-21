"""World-cycle cadence guard: a restart must not advance the world twice.

The cycle loop fires once immediately at boot. Before this guard, a
deploy restart landing just after a scheduled cycle advanced every
world again ~2 minutes later — the live logs of 2026-11-21 show cycles
at 22:51:30 and 22:53:18 UTC, and the announcement channel got two
chained "Market Dropped" posts (2.00x -> 1.53x -> 1.06x, weather
rerolled) from the pair.
"""

from __future__ import annotations

import time

from tasks import Tasks


def test_second_advance_within_twelve_minutes_is_a_no_op():
    world = {"market_multiplier": 1.0, "strain_prices": {}, "district": {}}
    assert Tasks._advance_world(world) is True
    snapshot = dict(world)
    assert Tasks._advance_world(world) is False
    assert world == snapshot  # no price step, no weather reroll, nothing


def test_advance_resumes_after_the_guard_window():
    world = {
        "market_multiplier": 1.0,
        "strain_prices": {},
        "district": {},
        "last_cycle_at": time.time() - 13 * 60,
    }
    assert Tasks._advance_world(world) is True
    assert world["last_cycle_at"] > time.time() - 60


def test_legacy_world_without_a_stamp_advances():
    world = {"market_multiplier": 1.0, "strain_prices": {}, "district": {}}
    assert "last_cycle_at" not in world
    assert Tasks._advance_world(world) is True
    assert world["last_cycle_at"] > 0
