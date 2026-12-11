"""Audit finding D2: panel locks must not block navigation.

While a hub action (or a shop purchase) holds the single-flight lock,
navigation-class presses — selects, Refresh, Close — are admitted;
action/purchase presses are still rejected.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from economy import ShopView
from game_hub import GameHubView
from hub_shared import hub_custom_id


def _interaction(custom_id=None, component_type=None):
    data = {}
    if custom_id is not None:
        data["custom_id"] = custom_id
    if component_type is not None:
        data["component_type"] = component_type
    return SimpleNamespace(
        user=SimpleNamespace(id=42),
        guild_id=123,
        data=data,
        response=SimpleNamespace(send_message=AsyncMock()),
    )


def test_hub_navigation_admitted_during_held_lock():
    async def scenario():
        view = GameHubView(SimpleNamespace(bot=SimpleNamespace()), 42, 123)
        await view._action_lock.acquire()
        try:
            for kind in ("page", "seed", "qty", "conc", "steal", "casino"):
                interaction = _interaction(hub_custom_id(123, 42, kind))
                assert await view.interaction_check(interaction) is True, kind
                interaction.response.send_message.assert_not_awaited()
            for action in ("refresh", "close"):
                interaction = _interaction(hub_custom_id(123, 42, "act", action))
                assert await view.interaction_check(interaction) is True, action
                interaction.response.send_message.assert_not_awaited()
        finally:
            view._action_lock.release()

    asyncio.run(scenario())


def test_hub_action_press_still_rejected_during_held_lock():
    async def scenario():
        view = GameHubView(SimpleNamespace(bot=SimpleNamespace()), 42, 123)
        await view._action_lock.acquire()
        try:
            for action in ("plant", "sell_all", "daily", "steal_selected"):
                interaction = _interaction(hub_custom_id(123, 42, "act", action))
                assert await view.interaction_check(interaction) is False, action
                interaction.response.send_message.assert_awaited_once()
            # An unidentifiable press is treated as an action: lock applies.
            interaction = _interaction()
            assert await view.interaction_check(interaction) is False
        finally:
            view._action_lock.release()

    asyncio.run(scenario())


def test_hub_owner_gate_still_applies_during_held_lock():
    async def scenario():
        view = GameHubView(SimpleNamespace(bot=SimpleNamespace()), 42, 123)
        await view._action_lock.acquire()
        try:
            interaction = _interaction(hub_custom_id(123, 42, "page"))
            interaction.user = SimpleNamespace(id=999)
            assert await view.interaction_check(interaction) is False
        finally:
            view._action_lock.release()

    asyncio.run(scenario())


def test_shop_navigation_admitted_during_held_lock():
    async def scenario():
        view = ShopView(SimpleNamespace(), 42, 123)
        await view._purchase_lock.acquire()
        try:
            for custom_id in ("shop:category", "shop:item", "shop:quantity", "shop:refresh", "shop:close"):
                interaction = _interaction(custom_id)
                assert await view.interaction_check(interaction) is True, custom_id
                interaction.response.send_message.assert_not_awaited()
            # A select identified only by component_type is navigation too.
            interaction = _interaction(component_type=3)
            assert await view.interaction_check(interaction) is True
        finally:
            view._purchase_lock.release()

    asyncio.run(scenario())


def test_shop_buy_still_rejected_during_held_lock():
    async def scenario():
        view = ShopView(SimpleNamespace(), 42, 123)
        await view._purchase_lock.acquire()
        try:
            interaction = _interaction("shop:buy", component_type=2)
            assert await view.interaction_check(interaction) is False
            interaction.response.send_message.assert_awaited_once()
            # An unidentifiable press is treated as a purchase: lock applies.
            interaction = _interaction()
            assert await view.interaction_check(interaction) is False
        finally:
            view._purchase_lock.release()

    asyncio.run(scenario())
