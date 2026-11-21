from progression_core import check_achievements
from scoped_database import make_default_profile


def _profile(**overrides):
    profile = make_default_profile()
    profile.update(overrides)
    return profile


def test_first_prestige_achievement_unlocks_and_pays_into_fresh_save():
    profile = _profile(prestige=1, grams=1_000)
    unlocked = {entry["id"] for entry in check_achievements(profile)}
    assert "first_prestige" in unlocked
    assert "prestige_legacy" not in unlocked
    assert profile["grams"] == 1_000 + 25_000


def test_prestige_five_unlocks_both_prestige_achievements():
    profile = _profile(prestige=5)
    unlocked = {entry["id"] for entry in check_achievements(profile)}
    assert {"first_prestige", "prestige_legacy"} <= unlocked


def test_grow_crew_ownership_unlocks_foreman():
    profile = _profile()
    profile["items"] = {"grow crew": 1}
    unlocked = {entry["id"] for entry in check_achievements(profile)}
    assert "crew_foreman" in unlocked


def test_war_achievements_track_wars_won():
    profile = _profile()
    profile["stats"]["wars_won"] = 1
    unlocked = {entry["id"] for entry in check_achievements(profile)}
    assert "first_war" in unlocked
    assert "turf_boss" not in unlocked

    profile = _profile()
    profile["stats"]["wars_won"] = 5
    unlocked = {entry["id"] for entry in check_achievements(profile)}
    assert {"first_war", "turf_boss"} <= unlocked


def test_no_new_achievements_for_a_fresh_profile():
    profile = _profile()
    unlocked = {entry["id"] for entry in check_achievements(profile)}
    assert not (
        {"first_prestige", "prestige_legacy", "crew_foreman", "first_war", "turf_boss"}
        & unlocked
    )
