"""Seasonal rotation contract: calendar windows (including the
year-wrapping winter season), spotlight pricing, baseline-based goal
progress, and once-per-instance rewards through the achievement engine.
"""

from __future__ import annotations

import datetime as dt

import seasons
from progression_core import check_achievements
from scoped_database import make_default_profile


def _at(iso: str) -> dt.datetime:
    return dt.datetime.fromisoformat(iso).replace(tzinfo=dt.timezone.utc)


def test_windows_and_the_wrapping_winter_instance():
    active = seasons.season_at(_at("2026-12-25"))
    assert active[0].season_id == "winter_frost"
    assert active[1] == "winter_frost:2026"  # keyed by the year it STARTED
    assert seasons.season_at(_at("2027-01-10"))[1] == "winter_frost:2026"
    assert seasons.season_at(_at("2027-01-16")) is None
    assert seasons.season_at(_at("2026-11-21")) is None
    upcoming, starts = seasons.next_season(_at("2026-11-21"))
    assert upcoming.season_id == "winter_frost"
    assert starts == dt.date(2026, 12, 1)


def test_spotlight_only_for_the_seasons_strain():
    assert seasons.spotlight_multiplier("white widow", now=_at("2026-12-25")) == 1.25
    assert seasons.spotlight_multiplier("White Widow", now=_at("2026-12-25")) == 1.25
    assert seasons.spotlight_multiplier("og kush", now=_at("2026-12-25")) == 1.0
    assert seasons.spotlight_multiplier("white widow", now=_at("2026-11-21")) == 1.0


_REAL_SEASON_AT = seasons.season_at


def _real_winter():
    return _REAL_SEASON_AT(_at("2026-12-25"))


def test_goals_award_once_per_instance_from_baselines(monkeypatch):
    monkeypatch.setattr(seasons, "season_at", lambda now=None: _real_winter())
    profile = make_default_profile()
    profile["stats"] = {"harvested": 1000, "total_earned": 5_000_000, "concentrate_made": 900}

    # First check during the season only records baselines.
    first = check_achievements(profile)
    assert not [u for u in first if u["id"].startswith("season_")]
    profile["stats"]["harvested"] += 300  # the winter harvest goal
    unlocked = check_achievements(profile)
    season_unlocks = [u for u in unlocked if u["id"].startswith("season_winter_frost:2026_")]
    assert [u["id"] for u in season_unlocks] == ["season_winter_frost:2026_0"]
    assert profile["grams"] >= 25_000

    # The same goal never pays twice in the same instance.
    unlocked_again = check_achievements(profile)
    assert not [u for u in unlocked_again if u["id"].startswith("season_")]

    # Next year's instance can be earned again.
    monkeypatch.setattr(
        seasons,
        "season_at",
        lambda now=None: (seasons.SEASONS[3], "winter_frost:2027", dt.date(2028, 1, 15)),
    )
    check_achievements(profile)  # first touch of the new instance: baseline only
    profile["stats"]["harvested"] += 300
    unlocked_next = check_achievements(profile)
    assert [u["id"] for u in unlocked_next if u["id"].startswith("season_")] == [
        "season_winter_frost:2027_0"
    ]


def test_no_season_no_baselines_no_awards(monkeypatch):
    monkeypatch.setattr(seasons, "season_at", lambda now=None: None)
    profile = make_default_profile()
    profile["stats"] = {"harvested": 10**9, "total_earned": 10**12, "concentrate_made": 10**9}
    unlocked = check_achievements(profile)
    assert not [u for u in unlocked if u["id"].startswith("season_")]
    assert "season_baselines" not in profile or profile["season_baselines"] == {}
