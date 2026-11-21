"""Lab quality pricing: concentrate value follows the flower that made it.

Before this, the lab priced every gram off a flat $50 x value_mult, so
the optimal feed was permanently the worst flower in the game (Schwag)
and the lab lost to raw flower sales for every strain past level 3.
Now a gram prices at input_value x premium / yield_ratio — the flower's
own value, concentrated, plus the type's processing premium.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from economy_integrity import (  # noqa: E402
    batch_input_value,
    concentrate_unit_value,
    merge_concentrate_quality,
    stock_input_value,
)
from game_data import CONCENTRATE_TYPES, GROWTH_CYCLES  # noqa: E402


def test_batch_input_value_is_grams_weighted():
    assert batch_input_value({"schwag": 10}) == 15.0
    mixed = batch_input_value({"schwag": 5, "durban poison": 5})
    assert mixed == (15 * 5 + 2800 * 5) / 10
    assert batch_input_value({}) == 15.0  # unrecorded feed = worst flower
    assert batch_input_value(None) == 15.0
    assert batch_input_value({"not a strain": 3}) == 15.0


def test_schwag_rosin_is_no_longer_the_best_deal_in_the_lab():
    rosin = CONCENTRATE_TYPES["rosin"]
    unit = concentrate_unit_value(5.0, input_value=15.0, conc_data=rosin)
    assert unit == int(15 * 1.25 / 0.18)  # $104, down from the flat $250
    per_flower_gram = unit * rosin["yield_ratio"]
    assert per_flower_gram < 45  # the old flat price paid $45 per Schwag gram


def test_lab_beats_raw_sale_by_the_premium_for_every_strain_and_type():
    for strain, data in GROWTH_CYCLES.items():
        raw = float(data["base_value"])
        for c_type, conc in CONCENTRATE_TYPES.items():
            unit = concentrate_unit_value(
                conc["value_mult"], input_value=raw, conc_data=conc
            )
            per_flower_gram = unit * float(conc["yield_ratio"])
            assert per_flower_gram >= raw * 1.05, (strain, c_type, per_flower_gram, raw)
            assert per_flower_gram <= raw * 1.60, (strain, c_type, per_flower_gram, raw)


def test_legacy_stock_price_is_unchanged_without_a_quality_record():
    profile = {"concentrates": {"rosin": 10}}
    for c_type, conc in CONCENTRATE_TYPES.items():
        legacy = stock_input_value(profile, c_type, conc)
        priced = concentrate_unit_value(
            conc["value_mult"], input_value=legacy, conc_data=conc
        )
        assert priced == int(50 * conc["value_mult"]), c_type


def test_merge_quality_weights_existing_stock_and_new_batches():
    profile = {"concentrates": {"rosin": 10}, "concentrate_quality": {"rosin": 100.0}}
    merge_concentrate_quality(profile, [("rosin", 10, {"durban poison": 40})])
    # merge runs BEFORE the new grams land in stock: (10x100 + 10x2800) / 20
    assert profile["concentrate_quality"]["rosin"] == (1000 + 28000) / 20


def test_merge_quality_without_prior_record_uses_batch_value():
    profile = {"concentrates": {}}
    merge_concentrate_quality(profile, [("wax", 4, {"blue dream": 27})])
    assert profile["concentrate_quality"]["wax"] == 500.0
    tracked = stock_input_value(profile, "wax", CONCENTRATE_TYPES["wax"])
    assert tracked == 500.0


def test_tracked_quality_survives_and_prices_top_shelf():
    profile = {
        "concentrates": {"diamonds": 2},
        "concentrate_quality": {"diamonds": 2800.0},
    }
    unit = concentrate_unit_value(
        12.0,
        input_value=stock_input_value(profile, "diamonds", CONCENTRATE_TYPES["diamonds"]),
        conc_data=CONCENTRATE_TYPES["diamonds"],
    )
    assert unit == int(2800 * 1.50 / 0.05)
