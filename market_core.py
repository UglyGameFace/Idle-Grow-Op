"""Per-strain market prices.

Until now the market was a single world-wide multiplier: every strain
paid the same percentage, so there was never a reason to watch prices,
hold a harvest, or plant what is rising. Each strain now carries its own
price index in ``world["strain_prices"]`` that random-walks every world
cycle, mean-reverts toward 1.0, and occasionally surges or crashes. The
world multiplier remains as the market *mood* (weather, events); a sale
pays base value x mood x strain index x district x prestige.
"""

from __future__ import annotations

import random as _random

from game_data import GROWTH_CYCLES

STRAIN_PRICE_FLOOR = 0.55
STRAIN_PRICE_CEILING = 1.90
MEAN_REVERSION = 0.08
SHOCK_SIGMA = 0.055
SURGE_CHANCE = 0.0008
CRASH_CHANCE = 0.0007
# A single-cycle jump at least this large is announced as a market mover.
MOVER_DELTA = 0.30


def strain_price_multiplier(world: dict, strain_name: str) -> float:
    """The strain's current price index (1.0 when never priced)."""
    prices = world.get("strain_prices")
    if not isinstance(prices, dict):
        return 1.0
    try:
        value = float(prices.get(str(strain_name).lower().strip(), 1.0))
    except (TypeError, ValueError):
        return 1.0
    return min(STRAIN_PRICE_CEILING, max(STRAIN_PRICE_FLOOR, value))


def advance_strain_prices(world: dict, *, rng=_random) -> dict | None:
    """Advance every strain's price one cycle.

    Returns the biggest single-cycle mover (``{"strain", "from", "to"}``)
    when one strain jumped by at least ``MOVER_DELTA``, else ``None``.
    """
    prices = world.get("strain_prices")
    if not isinstance(prices, dict):
        prices = {}
    mover = None
    for name in GROWTH_CYCLES:
        current = strain_price_multiplier(world, name) if name in prices else 1.0
        roll = rng.random()
        if roll < SURGE_CHANCE:
            new = rng.uniform(1.45, STRAIN_PRICE_CEILING)
        elif roll < SURGE_CHANCE + CRASH_CHANCE:
            new = rng.uniform(STRAIN_PRICE_FLOOR, 0.72)
        else:
            walked = current * (1.0 + rng.gauss(0.0, SHOCK_SIGMA))
            new = walked + (1.0 - current) * MEAN_REVERSION
            new = min(STRAIN_PRICE_CEILING, max(STRAIN_PRICE_FLOOR, new))
        prices[name] = round(float(new), 3)
        delta = abs(new - current)
        if delta >= MOVER_DELTA and (mover is None or delta > mover["delta"]):
            mover = {
                "strain": name,
                "from": round(float(current), 3),
                "to": round(float(new), 3),
                "delta": delta,
            }
    world["strain_prices"] = prices
    if mover is not None:
        mover.pop("delta", None)
    world["last_market_mover"] = mover
    return mover


def market_board(world: dict) -> list[tuple[str, float]]:
    """Every strain with its price index, hottest first."""
    board = [(name, strain_price_multiplier(world, name)) for name in GROWTH_CYCLES]
    board.sort(key=lambda entry: entry[1], reverse=True)
    return board
