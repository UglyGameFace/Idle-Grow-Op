from collections.abc import Callable, Iterable, Mapping, MutableMapping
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
    return amount


CONCENTRATE_BASE_VALUE = 50


def concentrate_unit_value(
    value_mult: Any,
    *,
    market_multiplier: float = 1.0,
    district_multiplier: float = 1.0,
    prestige_multiplier_value: float = 1.0,
) -> int:
    """The one true sell price of a gram of concentrate.

    Both the sale itself (/sellconc) and every value shown to the player
    (the lab stock display) price through here, so the number a player
    sees is the number they are paid. Base: $50 x the concentrate's
    value_mult, scaled by market mood, district control, and prestige.
    """
    try:
        mult = float(value_mult)
    except (TypeError, ValueError):
        mult = 2.0
    return max(
        0,
        int(
            CONCENTRATE_BASE_VALUE
            * mult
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
