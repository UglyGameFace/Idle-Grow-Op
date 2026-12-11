"""Storage-agnostic Enterprise progression logic.

Every function mutates one supplied guild-profile dictionary. This module owns
no Discord client, database manager, cache, task, or environment configuration.
"""

from __future__ import annotations

import datetime as dt
import random
import time
from typing import Any
from zoneinfo import ZoneInfo

from economy_integrity import percentage_of, round_half_up
from progression_data import ACHIEVEMENTS, DAILY_QUEST_TEMPLATES

NY_TZ = ZoneInfo("America/New_York")


def _today(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now(NY_TZ)).date().isoformat()


def _yesterday(now: dt.datetime | None = None) -> str:
    return ((now or dt.datetime.now(NY_TZ)).date() - dt.timedelta(days=1)).isoformat()


def _integer(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


PRESTIGE_REQUIRED_LEVEL = 50
PRESTIGE_BONUS_PER_LEVEL = 0.05


def prestige_level(profile: dict) -> int:
    return max(0, _integer(profile.get("prestige", 0)))


def prestige_multiplier(profile: dict) -> float:
    """Permanent value multiplier earned from prestige levels.

    Applied to flower sell prices and lab concentrate values; crime uses
    its own tuned prestige scaling.
    """
    return 1.0 + PRESTIGE_BONUS_PER_LEVEL * prestige_level(profile)


def prestige_eligible(profile: dict) -> bool:
    return _integer(profile.get("level", 1), 1) >= PRESTIGE_REQUIRED_LEVEL


def xp_needed_for_level(level: Any) -> int:
    """Return the canonical XP required to advance from the supplied level."""
    resolved = max(1, _integer(level, 1))
    return int(100 * (resolved ** 1.5))


def reconcile_level_xp(profile: dict) -> list[int]:
    """Normalize stored level/XP and apply every already-earned level-up.

    Legacy profiles may contain XP above the current level threshold from older
    progression implementations. This helper is intentionally deterministic and
    idempotent so persistence can repair that state once when a profile is loaded.
    """
    level = max(1, _integer(profile.get("level"), 1))
    xp = max(0, _integer(profile.get("xp")))
    reached: list[int] = []

    while xp >= xp_needed_for_level(level):
        xp -= xp_needed_for_level(level)
        level += 1
        reached.append(level)

    profile["level"] = level
    profile["xp"] = xp
    return reached


def credit_xp(profile: dict, amount: Any) -> list[int]:
    """Credit non-negative XP and apply every level-up crossed by the balance."""
    gained = max(0, _integer(amount))
    profile["xp"] = max(0, _integer(profile.get("xp"))) + gained
    return reconcile_level_xp(profile)


def ensure_progression(profile: dict) -> None:
    profile.setdefault("stats", {})
    if not isinstance(profile["stats"], dict):
        profile["stats"] = {}
    if not isinstance(profile.get("achievements"), list):
        profile["achievements"] = []
    if not isinstance(profile.get("achievement_ts"), dict):
        profile["achievement_ts"] = {}
    if not isinstance(profile.get("daily_quests"), list):
        profile["daily_quests"] = []
    profile.setdefault("daily_quest_date", "")
    profile.setdefault("daily_quests_bonus_claimed", False)
    profile.setdefault("daily_streak", 0)
    profile.setdefault("last_daily_claim", "")


def _eligible_templates(profile: dict) -> list:
    level = max(1, _integer(profile.get("level"), 1))
    templates = [item for item in DAILY_QUEST_TEMPLATES if item.min_level <= level]
    if not profile.get("crew_id"):
        templates = [item for item in templates if item.event != "crew_deposit_cash"]
    return templates or list(DAILY_QUEST_TEMPLATES)


def ensure_daily_quests(profile: dict, *, user_id: int | None = None) -> bool:
    ensure_progression(profile)
    today = _today()
    existing = profile.get("daily_quests") or []
    if profile.get("daily_quest_date") == today and existing:
        return False

    templates = _eligible_templates(profile)
    rng = random.Random(f"{today}:{user_id or 0}:{profile.get('level', 1)}")
    rng.shuffle(templates)
    selected = templates[:3]
    quests = []
    for item in selected:
        target = rng.randint(item.target_min, item.target_max)
        difficulty = max(1.0, target / 3.0)
        level = max(1, _integer(profile.get("level"), 1))
        quests.append(
            {
                "id": item.id,
                "name": item.name,
                "desc": item.desc,
                "event": item.event,
                "target": max(1, target),
                "progress": 0,
                "reward_cash": round_half_up((300 + level * 35) * difficulty),
                "reward_xp": round_half_up((40 + level * 6) * difficulty),
                "completed": False,
            }
        )
    profile["daily_quests"] = quests
    profile["daily_quest_date"] = today
    profile["daily_quests_bonus_claimed"] = False
    return True


def _completion_bonus(profile: dict) -> dict | None:
    quests = profile.get("daily_quests") or []
    if not quests or profile.get("daily_quests_bonus_claimed"):
        return None
    if not all(bool(item.get("completed")) for item in quests if isinstance(item, dict)):
        return None
    total_cash = sum(_integer(item.get("reward_cash")) for item in quests)
    total_xp = sum(_integer(item.get("reward_xp")) for item in quests)
    bonus = {
        "bonus_cash": max(250, percentage_of(total_cash, 0.25)),
        "bonus_xp": max(150, percentage_of(total_xp, 0.25)),
    }
    profile["grams"] = _integer(profile.get("grams")) + bonus["bonus_cash"]
    credit_xp(profile, bonus["bonus_xp"])
    profile["daily_quests_bonus_claimed"] = True
    return bonus


def add_progress(
    profile: dict,
    event: str,
    amount: int = 1,
    *,
    user_id: int | None = None,
) -> dict:
    refreshed = ensure_daily_quests(profile, user_id=user_id)
    normalized_event = str(event or "").strip().lower()
    amount = _integer(amount, 1)
    if not normalized_event or amount <= 0:
        return {"refreshed": refreshed, "completed": [], "bonus": None}

    completed = []
    for quest in profile.get("daily_quests") or []:
        if not isinstance(quest, dict):
            continue
        if str(quest.get("event") or "").lower() != normalized_event:
            continue
        if quest.get("completed"):
            continue
        target = max(1, _integer(quest.get("target"), 1))
        quest["progress"] = min(target, _integer(quest.get("progress")) + amount)
        if quest["progress"] >= target:
            quest["completed"] = True
            cash = max(0, _integer(quest.get("reward_cash")))
            xp = max(0, _integer(quest.get("reward_xp")))
            profile["grams"] = _integer(profile.get("grams")) + cash
            credit_xp(profile, xp)
            completed.append(
                {
                    "id": quest.get("id"),
                    "name": quest.get("name"),
                    "reward_cash": cash,
                    "reward_xp": xp,
                }
            )
    return {
        "refreshed": refreshed,
        "completed": completed,
        "bonus": _completion_bonus(profile),
    }


def check_achievements(profile: dict) -> list[dict]:
    ensure_progression(profile)
    owned = set(profile.get("achievements") or [])
    timestamps = profile.get("achievement_ts") or {}
    unlocked = []
    for achievement_id, achievement in ACHIEVEMENTS.items():
        if achievement_id in owned:
            continue
        try:
            earned = achievement.earned(profile)
        except Exception:
            earned = False
        if not earned:
            continue
        profile["achievements"].append(achievement_id)
        timestamps[achievement_id] = time.time()
        profile["grams"] = _integer(profile.get("grams")) + achievement.reward_cash
        credit_xp(profile, achievement.reward_xp)
        unlocked.append(
            {
                "id": achievement_id,
                "name": achievement.name,
                "reward_cash": achievement.reward_cash,
                "reward_xp": achievement.reward_xp,
            }
        )
    profile["achievement_ts"] = timestamps
    unlocked.extend(_check_seasonal_achievements(profile))
    return unlocked


def _check_seasonal_achievements(profile: dict) -> list[dict]:
    """Award the active season's goals, once per season instance.

    Progress is measured from a baseline of the lifetime counters taken
    the first time the profile is checked during the season, so no event
    funnel needed changing to track seasons.
    """
    from seasons import season_at

    active = season_at()
    if active is None:
        return []
    season, instance_key, _ends = active
    stats = profile.setdefault("stats", {})
    baselines = profile.setdefault("season_baselines", {})
    if instance_key not in baselines:
        baselines[instance_key] = {
            "harvested": _integer(stats.get("harvested")),
            "total_earned": _integer(stats.get("total_earned")),
            "concentrate_made": _integer(stats.get("concentrate_made")),
        }
    baseline = baselines[instance_key]
    owned = set(profile.get("achievements") or [])
    timestamps = profile.get("achievement_ts") or {}
    unlocked = []
    for index, goal in enumerate(season.goals):
        achievement_id = f"season_{instance_key}_{index}"
        if achievement_id in owned:
            continue
        progress = _integer(stats.get(goal.metric)) - _integer(baseline.get(goal.metric))
        if progress < goal.target:
            continue
        profile["achievements"].append(achievement_id)
        timestamps[achievement_id] = time.time()
        profile["grams"] = _integer(profile.get("grams")) + goal.reward_cash
        credit_xp(profile, goal.reward_xp)
        unlocked.append(
            {
                "id": achievement_id,
                "name": f"{season.emoji} {goal.label}",
                "reward_cash": goal.reward_cash,
                "reward_xp": goal.reward_xp,
            }
        )
    profile["achievement_ts"] = timestamps
    return unlocked


def daily_claimed_today(profile: dict) -> bool:
    """True when the profile's daily grow reward was already claimed today."""

    return profile.get("last_daily_claim") == _today()


def claim_daily(
    profile: dict,
    *,
    user_id: int | None = None,
    reward_multiplier: float = 1.0,
) -> dict:
    ensure_progression(profile)
    today = _today()
    if profile.get("last_daily_claim") == today:
        return {
            "ok": False,
            "already": True,
            "streak": _integer(profile.get("daily_streak")),
            "cash": 0,
            "xp": 0,
            "msg": "Already claimed today.",
        }

    if profile.get("last_daily_claim") == _yesterday():
        profile["daily_streak"] = _integer(profile.get("daily_streak")) + 1
    else:
        profile["daily_streak"] = 1
    profile["last_daily_claim"] = today

    level = max(1, _integer(profile.get("level"), 1))
    streak = max(1, _integer(profile.get("daily_streak"), 1))
    multiplier = 1.0 + min(1.0, streak / 30.0) * 0.60
    reward_multiplier = max(0.0, float(reward_multiplier))
    cash = round_half_up((400 + level * 45) * multiplier * reward_multiplier)
    xp = round_half_up((80 + level * 8) * multiplier * reward_multiplier)
    profile["grams"] = _integer(profile.get("grams")) + cash
    credit_xp(profile, xp)
    stats = profile.setdefault("stats", {})
    stats["daily_claims"] = _integer(stats.get("daily_claims")) + 1
    ensure_daily_quests(profile, user_id=user_id)
    return {
        "ok": True,
        "already": False,
        "streak": streak,
        "cash": cash,
        "xp": xp,
        "msg": "Claimed daily reward.",
    }
