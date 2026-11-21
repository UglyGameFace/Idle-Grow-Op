"""Seasonal rotation — recurring themed windows with a spotlight strain
and per-season goals.

Seasons recur annually on fixed calendar windows (four a year, with
breathing room between them). Each season spotlights one strain that
sells for +25% while the season runs, and offers three goals measured
from the player's lifetime counters (harvests, earnings, concentrates):
the first time a profile is checked during a season, a baseline of those
counters is recorded, and goal progress is everything earned since.
Goals pay out once per season instance through the normal achievement
engine, so a returning season next year can be earned again.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

SPOTLIGHT_BONUS = 1.25


@dataclass(frozen=True)
class SeasonGoal:
    metric: str  # key into the lifetime stats dict
    label: str
    target: int
    reward_cash: int
    reward_xp: int


@dataclass(frozen=True)
class Season:
    season_id: str
    name: str
    emoji: str
    tagline: str
    start: tuple[int, int]  # (month, day)
    end: tuple[int, int]  # (month, day); earlier than start = wraps the year
    spotlight_strain: str
    goals: tuple[SeasonGoal, ...]


def _goals(harvested: int, earned: int, concentrate: int) -> tuple[SeasonGoal, ...]:
    return (
        SeasonGoal("harvested", f"Harvest {harvested:,} plants this season", harvested, 25_000, 3_000),
        SeasonGoal("total_earned", f"Earn ${earned:,} this season", earned, 40_000, 5_000),
        SeasonGoal("concentrate_made", f"Process {concentrate:,}g of concentrates this season", concentrate, 60_000, 8_000),
    )


SEASONS: tuple[Season, ...] = (
    Season(
        "spring_grow_off", "Spring Grow-Off", "🌸",
        "Fresh starts and fast sprouts — Purple Haze season is in.",
        (3, 20), (4, 30), "purple haze", _goals(150, 250_000, 150),
    ),
    Season(
        "summer_blaze", "Summer Blaze", "☀️",
        "Long days, tall plants — Sour Diesel season is in.",
        (6, 21), (7, 31), "sour diesel", _goals(200, 500_000, 250),
    ),
    Season(
        "harvest_fest", "Harvest Fest", "🎃",
        "The big harvest — Granddaddy Purp season is in.",
        (10, 1), (10, 31), "granddaddy purp", _goals(250, 750_000, 300),
    ),
    Season(
        "winter_frost", "Winter Frost Grow", "❄️",
        "Cold nights, frosty buds — White Widow season is in.",
        (12, 1), (1, 15), "white widow", _goals(300, 1_000_000, 400),
    ),
)


def _as_date(now: dt.datetime | None) -> dt.date:
    return (now or dt.datetime.now(dt.timezone.utc)).date()


def _window(season: Season, year: int) -> tuple[dt.date, dt.date]:
    start = dt.date(year, *season.start)
    end_year = year + 1 if season.end < season.start else year
    return start, dt.date(end_year, *season.end)


def season_at(now: dt.datetime | None = None) -> tuple[Season, str, dt.date] | None:
    """(season, instance_key, ends_on) for the active season, or None."""
    today = _as_date(now)
    for season in SEASONS:
        for year in (today.year - 1, today.year):
            start, end = _window(season, year)
            if start <= today <= end:
                return season, f"{season.season_id}:{year}", end
    return None


def current_season(now: dt.datetime | None = None) -> Season | None:
    active = season_at(now)
    return active[0] if active else None


def next_season(now: dt.datetime | None = None) -> tuple[Season, dt.date]:
    """The next season to start, and the date it starts."""
    today = _as_date(now)
    upcoming = []
    for season in SEASONS:
        for year in (today.year, today.year + 1):
            start, _ = _window(season, year)
            if start > today:
                upcoming.append((start, season))
    start, season = min(upcoming)
    return season, start


def spotlight_multiplier(strain_name: str, *, now: dt.datetime | None = None) -> float:
    season = current_season(now)
    if season is not None and str(strain_name).strip().lower() == season.spotlight_strain:
        return SPOTLIGHT_BONUS
    return 1.0


def season_goal_progress(profile: dict, season: Season, instance_key: str) -> list[tuple[SeasonGoal, int, bool]]:
    """(goal, progress, completed) for one profile in one season instance.

    Read-only: baselines are recorded by the achievement engine, and a
    profile with no baseline yet has made no counted progress.
    """
    stats = profile.get("stats") or {}
    baselines = (profile.get("season_baselines") or {}).get(instance_key) or {}
    owned = set(profile.get("achievements") or [])
    rows = []
    for index, goal in enumerate(season.goals):
        current = int(stats.get(goal.metric, 0) or 0)
        baseline = int(baselines.get(goal.metric, current) or 0)
        progress = max(0, current - baseline)
        rows.append((goal, progress, f"season_{instance_key}_{index}" in owned))
    return rows
