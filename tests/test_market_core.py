import random
from types import SimpleNamespace
from unittest.mock import AsyncMock

from game_data import GROWTH_CYCLES
from market_core import (
    STRAIN_PRICE_CEILING,
    STRAIN_PRICE_FLOOR,
    advance_strain_prices,
    market_board,
    strain_price_multiplier,
)


class ScriptedRng:
    """random() returns a fixed roll; gauss is silent; uniform takes the low end."""

    def __init__(self, roll):
        self.roll = roll

    def random(self):
        return self.roll

    def gauss(self, mu, sigma):
        return 0.0

    def uniform(self, a, b):
        return a


def test_advance_prices_every_strain_within_bounds():
    world = {}
    advance_strain_prices(world, rng=random.Random(7))
    prices = world["strain_prices"]
    assert set(prices) == set(GROWTH_CYCLES)
    assert all(STRAIN_PRICE_FLOOR <= value <= STRAIN_PRICE_CEILING for value in prices.values())


def test_prices_mean_revert_toward_one():
    world = {"strain_prices": {name: 1.9 for name in GROWTH_CYCLES}}
    advance_strain_prices(world, rng=ScriptedRng(0.99))
    # No shock, no surge: a ceiling price must fall toward 1.0.
    assert all(value < 1.9 for value in world["strain_prices"].values())


def test_surge_and_crash_rolls_and_mover_reporting():
    world = {}
    mover = advance_strain_prices(world, rng=ScriptedRng(0.0))
    assert mover is not None
    assert mover["to"] >= 1.45
    assert strain_price_multiplier(world, mover["strain"]) == mover["to"]

    world = {}
    mover = advance_strain_prices(world, rng=ScriptedRng(0.015))
    assert mover is not None
    assert mover["to"] <= 0.72


def test_board_sorts_hottest_first_and_multiplier_defaults():
    world = {"strain_prices": {"schwag": 1.5, "gelato": 0.6}}
    board = market_board(world)
    assert board[0] == ("schwag", 1.5)
    assert board[-1] == ("gelato", 0.6)
    assert strain_price_multiplier({}, "schwag") == 1.0
    assert strain_price_multiplier(world, "not a strain") == 1.0


def test_world_cycle_no_longer_bakes_district_bonus(monkeypatch):
    # Import inside the test: the command-sync startup tests load the
    # tasks extension into a fresh bot, which replaces sys.modules["tasks"]
    # with a re-executed module object. Patching and calling must target
    # the same (current) module, or the patch lands on a stale copy.
    import tasks as tasks_module

    Tasks = tasks_module.Tasks

    stub = SimpleNamespace(
        random=lambda: 0.99,  # no special event
        choice=lambda seq: seq[0],
        choices=lambda seq, weights=None, k=1: [seq[0]],  # first weather (Sunny, price 1.10)
        uniform=lambda a, b: 1.0,  # no fluctuation
    )
    monkeypatch.setattr(tasks_module, "random", stub)
    world = {
        "event": None,
        "district": {"owner_crew_id": "crew-1", "multiplier": 1.10, "expires_at": 9e18},
        "market_multiplier": 1.0,
    }
    assert Tasks._advance_world(world) is True
    # Weather (1.10) x fluctuation (1.0) only — the old code produced 1.21
    # by baking the district bonus into everyone's prices.
    assert world["market_multiplier"] == 1.10
    # Strain prices advanced alongside the mood.
    assert set(world["strain_prices"]) == set(GROWTH_CYCLES)
