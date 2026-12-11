import re
from pathlib import Path

import pytest

from crime_integrity import (
    calculate_crew_payout,
    calculate_launder_outcome,
    calculate_raid_outcome,
    calculate_robbery_transfer,
)
from economy_integrity import (
    MAX_AMOUNT,
    percentage_of,
    require_positive_amount,
    round_half_up,
)


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "006_grams_nonnegative_check.sql"


def test_percentage_of_is_exact_and_deterministic():
    assert percentage_of(1000, 0.85) == 850
    assert percentage_of(250, 0.30) == 75
    assert percentage_of(0, 0.85) == 0
    # Repeated calls land on the same whole units every time.
    assert {percentage_of(12345, 0.85) for _ in range(5)} == {10493}


def test_percentage_of_rounds_half_up_instead_of_truncating():
    # 101 * 0.5 = 50.5: truncation gave 50, half-up gives 51.
    assert percentage_of(101, 0.5) == 51
    # 999 * 0.20 = 199.8 -> 200, not 199.
    assert percentage_of(999, 0.20) == 200
    # Below the half it still rounds down.
    assert percentage_of(1001, 0.30) == 300


def test_round_half_up():
    assert round_half_up(2.5) == 3
    assert round_half_up(2.4) == 2
    assert round_half_up(453.9) == 454
    assert round_half_up(100.0) == 100


def test_crime_calculators_use_half_up_percentage_math():
    # Launder fee: 101 * 0.5 = 50.5 -> fee 51, clean 50 (was fee 50).
    outcome = calculate_launder_outcome(101, dirty_balance=1000, fee_rate=0.5)
    assert outcome.fee == 51
    assert outcome.clean_received == 50
    assert outcome.dirty_spent == 101

    # Robbery: 101 * 0.5 = 50.5 -> 51 (was 50).
    assert calculate_robbery_transfer(101, 0.5) == 51

    # Crew bank cut: 1005 * 0.30 = 301.5 -> 302 (was 301).
    payout = calculate_crew_payout(1005, 1, bank_rate=0.30)
    assert payout.crew_bank_gain == 302
    assert payout.member_gain == 703
    assert payout.distributed_total == 1005
    assert payout.remainder == 0

    # Raid: 1005 * 0.5 = 502.5 -> stolen 503; 503 * 0.85 = 427.55 -> 428.
    raid = calculate_raid_outcome(
        1005, 0, steal_rate=0.5, steal_cap=10000, attacker_keep_rate=0.85
    )
    assert raid.stolen == 503
    assert raid.attacker_gain == 428
    assert raid.destroyed_fee == 75
    assert raid.defender_balance == 502
    assert raid.attacker_balance == 428


def test_require_positive_amount_upper_bound():
    assert require_positive_amount(MAX_AMOUNT) == MAX_AMOUNT
    assert require_positive_amount(str(MAX_AMOUNT)) == MAX_AMOUNT
    with pytest.raises(ValueError, match="at most"):
        require_positive_amount(MAX_AMOUNT + 1)
    with pytest.raises(ValueError, match="at most"):
        require_positive_amount("99999999999999999999999999")


def test_require_positive_amount_below_the_bound_is_unchanged():
    assert require_positive_amount(1) == 1
    assert require_positive_amount("42") == 42
    assert require_positive_amount(8_690_678) == 8_690_678
    for bad in (0, -5, "abc", "1.5", True, None):
        with pytest.raises(ValueError):
            require_positive_amount(bad)


def _check_holds(profile_data) -> bool:
    """The migration's CHECK semantics over one profile blob."""
    grams = profile_data.get("grams")
    if grams is None:
        return True  # NULL passes a CHECK, as in Postgres.
    return int(grams) >= 0


def test_grams_check_fixture_worst_realistic_rows():
    # The worst rows the live scan (2026-12-11) proves the table can
    # hold today, plus the boundary cases around them.
    for blob in (
        {"grams": 0},
        {"grams": 500},
        {"grams": 8_690_678},  # richest live balance at scan time
        {"grams": MAX_AMOUNT},
        {"dirty_cash": 25},  # grams key missing -> NULL -> passes
        {},
    ):
        assert _check_holds(blob), blob
    assert not _check_holds({"grams": -1})


def test_grams_check_migration_contract():
    source = MIGRATION.read_text(encoding="utf-8")

    assert "add constraint guild_profiles_grams_nonnegative" in source
    assert re.search(r"check \(\(data ->> 'grams'\)::bigint >= 0\)", source)
    assert "values ('006_grams_nonnegative_check')" in source
    assert source.lstrip().startswith("begin;")
    assert source.rstrip().endswith("commit;")
