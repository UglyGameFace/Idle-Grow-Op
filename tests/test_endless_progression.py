"""Endless-progression contract: the game has no finish line.

Levels, prestige, and money are uncapped by construction. These tests pin
the milestone ladders: every ladder's targets strictly increase, and the
far rungs are multi-year chases by the game's own math (Prestige 50 needs
at least 50 full 1->50 climbs; Level 200 needs ~22M XP in one climb).
"""

from __future__ import annotations

from progression_core import xp_needed_for_level
from progression_data import ACHIEVEMENTS

LADDERS = {
    "harvested": ["first_grow", "green_thumb", "master_grower", "green_empire", "industrial_farmer"],
    "earned": ["weed_baron", "mogul", "diamond_hands", "kingpin_eternal"],
    "concentrate": ["dab_king", "extraction_artist", "master_extractor"],
    "heists": ["heist_winner", "heist_vet", "gentleman_thief"],
    "level": ["iron_lungs", "high_tolerance", "beyond_tolerance", "no_ceiling"],
    "streak": ["loyalist", "century_club"],
    "wars": ["first_war", "turf_boss", "warlord"],
    "prestige": ["first_prestige", "prestige_legacy", "eternal_return", "beyond_the_ladder", "never_ending_grow"],
}


def _target(achievement_id: str) -> int:
    return ACHIEVEMENTS[achievement_id].progress({})[1]


def test_achievement_count():
    assert len(ACHIEVEMENTS) == 38


def test_every_ladder_strictly_increases():
    for ladder, ids in LADDERS.items():
        targets = [_target(aid) for aid in ids]
        assert targets == sorted(targets) and len(set(targets)) == len(targets), ladder


def test_the_far_rungs_are_years_away_by_the_games_own_math():
    one_climb = sum(xp_needed_for_level(level) for level in range(1, 50))
    assert _target("never_ending_grow") == 50
    assert one_climb * 50 >= 30_000_000  # lifetime XP floor for Prestige 50
    to_200 = sum(xp_needed_for_level(level) for level in range(1, 200))
    assert to_200 >= 20_000_000  # one-climb XP for Level 200
    assert _target("kingpin_eternal") == 1_000_000_000
    assert _target("no_ceiling") == 200


def test_new_rungs_award_and_trigger():
    profile = {"prestige": 10, "level": 1, "stats": {}, "achievements": [], "achievement_ts": {}}
    assert ACHIEVEMENTS["eternal_return"].earned(profile) is True
    assert ACHIEVEMENTS["beyond_the_ladder"].earned(profile) is False
