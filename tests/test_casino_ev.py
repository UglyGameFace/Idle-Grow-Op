"""Casino expected-value contract.

Every game's expected return is computed EXACTLY (full enumeration or the
closed-form weights), never sampled, so these bounds cannot flake. The
audit of 2026-11-21 found slots paying 1.56x and the wheel 1.43x in
expectation — unlimited money printers. Every game must stay at or below
a fair 1.0, and the two fixed games sit in their tuned bands.
"""

from __future__ import annotations

import itertools

from gambling import Gambling, slots_payout
from game_data import SLOTS_SYMBOLS


def test_slots_ev_is_a_real_house_edge():
    bet = 1000
    total = sum(
        slots_payout(list(row), bet)
        for row in itertools.product(SLOTS_SYMBOLS, repeat=3)
    )
    ev = total / 125 / bet
    assert 0.80 <= ev <= 0.88, f"slots EV {ev:.3f} outside the tuned band"


def test_slots_payout_shapes():
    assert slots_payout(["🍒", "🍒", "🍒"], 100) == 200
    assert slots_payout(["7️⃣", "7️⃣", "7️⃣"], 100) == 2500
    assert slots_payout(["🍋", "🍋", "🍇"], 100) == 150
    assert slots_payout(["🍋", "🍇", "🍇"], 100) == 150
    assert slots_payout(["🍋", "🍇", "🍋"], 100) == 0


def test_wheel_ev_is_a_real_house_edge():
    wheel = Gambling._WHEEL
    ev = sum(m * w for m, w in wheel) / sum(w for _, w in wheel)
    assert 0.88 <= ev <= 0.95, f"wheel EV {ev:.3f} outside the tuned band"
    assert max(m for m, _ in wheel) == 10.0  # the 10x prize still exists


def test_concentrate_unit_value_is_the_shared_50_base():
    from economy_integrity import concentrate_unit_value

    assert concentrate_unit_value(2.0) == 100  # hash at neutral factors
    assert concentrate_unit_value(5.0) == 250  # rosin
    assert concentrate_unit_value(5.0, prestige_multiplier_value=1.5) == 375
    assert concentrate_unit_value(5.0, market_multiplier=0.5) == 125
    assert concentrate_unit_value("junk") == 100  # malformed mult falls back


def test_strain_ladder_pays_more_per_hour_at_every_unlock():
    from game_data import GROWTH_CYCLES

    def per_hour(name):
        cfg = GROWTH_CYCLES[name]
        return (sum(cfg["yield"]) / 2) * cfg["base_value"] / (cfg["time"] / 3600)

    # Revenue per hour must strictly increase with unlock level: a new
    # unlock that pays less than an older strain is a trap. (The two
    # level-1 starters are exempt — they are peers, not a ladder step.)
    ladder = sorted(
        (cfg["level_req"], name)
        for name, cfg in GROWTH_CYCLES.items()
        if cfg["level_req"] > 1
    )
    rates = [per_hour(name) for _, name in ladder]
    assert rates == sorted(rates) and len(set(rates)) == len(rates), [
        (name, round(per_hour(name))) for _, name in ladder
    ]
