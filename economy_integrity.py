from collections.abc import Callable, Iterable, Mapping, MutableMapping
from decimal import ROUND_HALF_UP, Decimal
from math import ceil, sqrt
from typing import Any


def calculate_crew_power(levels: Iterable[int]) -> float:
    """Crew strength from member levels: sqrt of summed squares, scaled.

    The single power model for every crew-versus-crew system (raids,
    crew heists, turf wars), so a crew's strength means the same thing
    everywhere: high-level members count for far more than raw headcount.
    """
    values = [max(1, int(level)) for level in levels]
    if not values:
        return 0.0
    return sqrt(sum(level * level for level in values)) / 10.0


# The largest amount any validated flow may name. Live balances top out
# in the tens of millions; this bound sits ~5 orders of magnitude above
# that while staying far below the int64 range the persistence layer
# casts into, so an absurd typed amount is rejected here instead of
# failing (or overflowing) at flush time (finding D15).
MAX_AMOUNT = 1_000_000_000_000


def require_positive_amount(value: Any, *, minimum: int = 1) -> int:
    """Return a validated positive integer amount."""
    if isinstance(value, bool):
        raise ValueError("amount must be an integer")

    try:
        amount = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("amount must be an integer") from exc

    if str(value).strip() not in {str(amount), f"+{amount}"} and not isinstance(value, int):
        raise ValueError("amount must be an integer")
    if amount < minimum:
        raise ValueError(f"amount must be at least {minimum}")
    if amount > MAX_AMOUNT:
        raise ValueError(f"amount must be at most {MAX_AMOUNT:,}")
    return amount


def round_half_up(value: float) -> int:
    """Round a computed money value to an integer, halves rounding up.

    Replaces ``int(...)`` truncation at credit time, which destroyed the
    fractional part of every float-priced payout (finding D15). The
    value goes through ``str()`` so the decimal shown is the decimal
    rounded, with no binary float residue.
    """
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def percentage_of(amount: Any, rate: float) -> int:
    """``amount * rate`` as an integer, rounded half-up.

    The single helper for percentage credits/fees (launder fee, robbery
    fraction, crew bank cut, raid shares, quest bonuses): the rate is
    converted through ``str()`` so 0.85 means exactly 85/100, and the
    result is rounded half-up deterministically instead of truncated.
    """
    base = max(0, int(amount))
    result = Decimal(base) * Decimal(str(rate))
    return int(result.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


CONCENTRATE_BASE_VALUE = 50


def batch_input_value(flower_sources: Any) -> float:
    """Weighted-average base_value of the flower that fed one lab batch.

    ``flower_sources`` is the per-strain reservation recorded when the
    batch started. Missing or unrecorded feed prices at the Schwag floor:
    unrecorded flower is assumed to be the worst flower.
    """
    from game_data import GROWTH_CYCLES

    if not isinstance(flower_sources, dict) or not flower_sources:
        return float(GROWTH_CYCLES["schwag"]["base_value"])
    total = 0
    weighted = 0.0
    for strain, raw_qty in flower_sources.items():
        try:
            qty = int(raw_qty)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        data = GROWTH_CYCLES.get(str(strain).strip().lower())
        value = float(data["base_value"]) if data else float(GROWTH_CYCLES["schwag"]["base_value"])
        weighted += value * qty
        total += qty
    if total <= 0:
        return float(GROWTH_CYCLES["schwag"]["base_value"])
    return weighted / total


def merge_concentrate_quality(profile: dict, additions: Any) -> None:
    """Fold finished batches into the stock's tracked input quality.

    ``additions`` is a list of (concentrate_type, grams, flower_sources)
    for every batch collected in one round. The stock's quality record
    (profile["concentrate_quality"][type]) is the grams-weighted average
    base_value of the flower behind the grams currently in stock, so good
    flower makes valuable concentrate and trash flower makes cheap
    concentrate. Call BEFORE the collected grams are added to
    profile["concentrates"].
    """
    stock = profile.get("concentrates", {})
    quality = profile.setdefault("concentrate_quality", {})
    by_type: dict[str, list] = {}
    for c_type, qty, sources in additions:
        by_type.setdefault(str(c_type).strip().lower(), []).append((int(qty), sources))
    for c_type, parts in by_type.items():
        old_grams = max(0, int(stock.get(c_type, 0)))
        old_value = quality.get(c_type)
        weighted = 0.0
        grams = 0
        if old_grams > 0 and isinstance(old_value, (int, float)):
            weighted += float(old_value) * old_grams
            grams += old_grams
        for qty, sources in parts:
            if qty <= 0:
                continue
            weighted += batch_input_value(sources) * qty
            grams += qty
        if grams > 0:
            quality[c_type] = weighted / grams


def stock_input_value(profile: dict, concentrate_type: str, conc_data: dict) -> float:
    """The input-flower value a player's current stock of a type prices on.

    Tracked quality wins. Stock with no quality record is legacy stock
    from before quality pricing: it resolves to the exact input value
    that reproduces its pre-quality price ($50 x value_mult) under the
    quality formula, so no existing player's stock changes price.
    """
    quality = profile.get("concentrate_quality", {})
    tracked = quality.get(str(concentrate_type).strip().lower())
    if isinstance(tracked, (int, float)) and float(tracked) > 0:
        return float(tracked)
    value_mult = float(conc_data.get("value_mult", 2.0))
    yield_ratio = float(conc_data.get("yield_ratio", 0.15)) or 0.15
    premium = float(conc_data.get("premium", 1.0)) or 1.0
    return CONCENTRATE_BASE_VALUE * value_mult * yield_ratio / premium


def concentrate_unit_value(
    value_mult: Any,
    *,
    input_value: float | None = None,
    conc_data: dict | None = None,
    market_multiplier: float = 1.0,
    district_multiplier: float = 1.0,
    prestige_multiplier_value: float = 1.0,
) -> int:
    """The one true sell price of a gram of concentrate.

    Both the sale itself (/sellconc) and every value shown to the player
    (the lab stock display) price through here, so the number a player
    sees is the number they are paid.

    Quality pricing (input_value given): a gram is worth the flower that
    made it, concentrated — input_value x premium / yield_ratio, where
    premium is the type's processing premium over selling the flower
    raw (1.10x-1.50x). Trash flower makes cheap concentrate; top-shelf
    flower makes top-shelf concentrate. Without input_value, the legacy
    flat price applies: $50 x value_mult. Either way the result scales
    by market mood, district control, and prestige.
    """
    if input_value is not None and conc_data is not None:
        yield_ratio = float(conc_data.get("yield_ratio", 0.15)) or 0.15
        premium = float(conc_data.get("premium", 1.0)) or 1.0
        base = float(input_value) * premium / yield_ratio
    else:
        try:
            mult = float(value_mult)
        except (TypeError, ValueError):
            mult = 2.0
        base = CONCENTRATE_BASE_VALUE * mult
    return max(
        0,
        round_half_up(
            base
            * max(0.0, float(market_multiplier))
            * max(0.0, float(district_multiplier))
            * max(0.0, float(prestige_multiplier_value))
        ),
    )


def flower_required_for_output(output_amount: Any, yield_ratio: Any) -> int:
    """Calculate flower input without ever rounding the cost down."""
    amount = require_positive_amount(output_amount)
    ratio = float(yield_ratio)
    if ratio <= 0:
        raise ValueError("yield ratio must be positive")
    return max(1, ceil(amount / ratio))


def reserve_flower(stash: MutableMapping[str, Any], amount: Any) -> dict[str, int]:
    """Remove exactly ``amount`` flower and return the per-strain reservation.

    Validation occurs before mutation, so insufficient or malformed inventory leaves
    the stash unchanged.
    """
    required = require_positive_amount(amount)
    normalized: list[tuple[str, int]] = []
    total = 0
    for strain, raw_qty in stash.items():
        qty = int(raw_qty)
        if qty < 0:
            raise ValueError("flower inventory cannot be negative")
        normalized.append((strain, qty))
        total += qty

    if total < required:
        raise ValueError("not enough flower")

    reservation: dict[str, int] = {}
    remaining = required
    for strain, available in normalized:
        if remaining == 0:
            break
        taken = min(available, remaining)
        if taken <= 0:
            continue
        new_qty = available - taken
        if new_qty:
            stash[strain] = new_qty
        else:
            stash.pop(strain, None)
        reservation[strain] = taken
        remaining -= taken

    if remaining:
        raise RuntimeError("flower reservation did not consume the validated amount")
    return reservation


def restore_flower(stash: MutableMapping[str, Any], reservation: Mapping[str, Any]) -> None:
    """Return a prior flower reservation to its original strain buckets."""
    for strain, raw_qty in reservation.items():
        qty = int(raw_qty)
        if qty < 0:
            raise ValueError("reservation cannot contain negative flower")
        if qty:
            stash[strain] = int(stash.get(strain, 0)) + qty


def split_reservation_penalty(
    reservation: Mapping[str, Any], penalty_amount: Any
) -> tuple[dict[str, int], dict[str, int]]:
    """Split a reservation into consumed penalty and refundable flower."""
    penalty = max(0, int(penalty_amount))
    consumed: dict[str, int] = {}
    refundable: dict[str, int] = {}
    remaining_penalty = penalty

    for strain, raw_qty in reservation.items():
        qty = int(raw_qty)
        if qty < 0:
            raise ValueError("reservation cannot contain negative flower")
        used = min(qty, remaining_penalty)
        refund = qty - used
        if used:
            consumed[strain] = used
        if refund:
            refundable[strain] = refund
        remaining_penalty -= used

    return consumed, refundable


def validate_auction_prices(start_price: Any, buyout: Any = 0) -> tuple[int, int]:
    """Validate an auction's escrow prices before removing the seller's item."""
    start = require_positive_amount(start_price)
    try:
        buyout_amount = int(buyout)
    except (TypeError, ValueError) as exc:
        raise ValueError("buyout must be an integer") from exc

    if buyout_amount < 0:
        raise ValueError("buyout cannot be negative")
    if buyout_amount and buyout_amount < start:
        raise ValueError("buyout cannot be lower than the starting price")
    return start, buyout_amount


def validate_bid_amount(
    amount: Any,
    *,
    current_bid: Any,
    end_time: Any,
    now: float,
    allow_equal: bool = False,
) -> int:
    """Validate a bid before any bidder or seller balance is touched."""
    bid = require_positive_amount(amount)
    if now >= float(end_time):
        raise ValueError("auction has expired")
    floor = int(current_bid)
    if bid < floor or (bid == floor and not allow_equal):
        raise ValueError(
            "bid must meet the starting price"
            if allow_equal
            else "bid must be higher than the current bid"
        )
    return bid


def pot_upgrade_capacity(
    user: Mapping[str, Any],
    item_name: str,
    limits: Mapping[str, int],
    *,
    base_capacity: int = 3,
) -> int:
    """Return the new pot capacity or reject a purchase beyond its item limit."""
    clean_name = str(item_name).strip().lower()
    if clean_name not in limits:
        raise ValueError("unknown pot upgrade")

    items = user.get("items", {})
    owned = int(items.get(clean_name, 0)) if isinstance(items, Mapping) else 0
    limit = max(0, int(limits[clean_name]))
    if owned >= limit:
        raise ValueError("pot upgrade limit reached")

    current = max(base_capacity, int(user.get("max_pots", base_capacity)))
    return current + 1


def calculate_harvest_outcome(
    plants: Iterable[dict[str, Any]],
    *,
    now: float,
    strain_configs: Mapping[str, Mapping[str, Any]],
    grow_time_for_plant: Callable[[dict[str, Any]], int],
    yield_multiplier: float,
    randint: Callable[[int, int], int],
) -> dict[str, Any]:
    """Calculate a harvest without mutating player state."""
    if yield_multiplier < 0:
        raise ValueError("yield_multiplier cannot be negative")

    remaining_plants: list[dict[str, Any]] = []
    flower_by_strain: dict[str, int] = {}
    total_xp = 0
    harvested_count = 0

    for plant in plants:
        strain = str(plant.get("strain", "")).strip().lower()
        config = strain_configs.get(strain)
        if config is None:
            remaining_plants.append(plant)
            continue

        planted_at = float(plant.get("planted_at", now))
        grow_time = max(1, int(grow_time_for_plant(plant)))
        if now - planted_at < grow_time:
            remaining_plants.append(plant)
            continue

        minimum, maximum = config.get("yield", (5, 10))
        minimum = max(0, int(minimum))
        maximum = max(minimum, int(maximum))
        base_yield = randint(minimum, maximum)
        final_yield = max(0, int(base_yield * yield_multiplier))

        flower_by_strain[strain] = flower_by_strain.get(strain, 0) + final_yield
        total_xp += int(grow_time / 100) + 5
        harvested_count += 1

    return {
        "remaining_plants": remaining_plants,
        "flower_by_strain": flower_by_strain,
        "total_yield": sum(flower_by_strain.values()),
        "total_xp": total_xp,
        "harvested_count": harvested_count,
    }
