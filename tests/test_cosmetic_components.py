"""Audit cosmetics C1–C3: shop quantity select, platform link cap, SafeView timeout.

C1 — ShopQuantitySelect rendered permanently disabled for non-repeatable
items; the shop now omits it unless a seed (repeatable) is selected.
C2 — PlatformLinkView silently dropped link entries beyond its 20-button
cap; the view now tracks the overflow and the profile builders surface a
truncation notice.
C3 — SafeView.on_timeout only stopped the view, leaving children enabled
on any panel that owned its message; it now disables children and edits
the stored message when there is one.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from economy import Economy, ShopQuantitySelect, ShopView
from lab import LabMinigameView
from signature_views import PlatformLinkView
from utils import SafeView


ROOT = Path(__file__).resolve().parents[1]


def _shop_view(selected=None):
    cog = Economy(SimpleNamespace(db=SimpleNamespace()))
    view = ShopView(cog, 42, 123)
    view.selected_item = selected
    view.rebuild({"grams": 500, "level": 1, "items": {}})
    return view


def _quantity_selects(view):
    return [c for c in view.children if isinstance(c, ShopQuantitySelect)]


# --- C1 -----------------------------------------------------------------


def test_no_quantity_select_without_a_selection():
    view = _shop_view()
    assert _quantity_selects(view) == []


def test_no_quantity_select_for_non_repeatable_item():
    view = _shop_view("lights")  # equipment: buys one at a time
    assert _quantity_selects(view) == []


def test_quantity_select_present_and_enabled_for_seed():
    view = _shop_view("schwag seed")
    selects = _quantity_selects(view)
    assert len(selects) == 1
    assert selects[0].disabled is False


def test_shop_paging_controls_survive_the_quantity_change():
    view = _shop_view("schwag seed")
    custom_ids = {getattr(c, "custom_id", None) for c in view.children}
    assert {"shop:prev", "shop:next"} <= custom_ids
    assert view.item_page_count() >= 2  # the All catalog spans two pages


# --- C2 -----------------------------------------------------------------


def _entries(count):
    return [
        {
            "label": f"Platform {index}",
            "emoji": "🔗",
            "url": f"https://example.com/user{index}",
            "username": f"user{index}",
        }
        for index in range(count)
    ]


def test_platform_links_over_cap_are_tracked_and_noticed():
    view = PlatformLinkView(_entries(25))
    buttons = [c for c in view.children if isinstance(c, discord.ui.Button)]
    assert len(buttons) == PlatformLinkView.LINK_BUTTON_LIMIT == 20
    assert view.truncated is True
    assert view.hidden_link_count == 5
    notice = view.truncation_notice
    assert notice is not None
    assert "first 20" in notice
    assert "5 more" in notice


def test_platform_links_at_cap_have_no_notice():
    view = PlatformLinkView(_entries(20))
    assert len(view.children) == 20
    assert view.truncated is False
    assert view.truncation_notice is None


def test_platform_link_builders_surface_the_notice():
    source = (ROOT / "profile_signatures.py").read_text(encoding="utf-8")
    # Both panel builders (full profile + live signature) consume it.
    assert source.count("truncation_notice") >= 2


# --- C3 -----------------------------------------------------------------


class _StoredMessageView(SafeView):
    def __init__(self):
        super().__init__(timeout=0.01)
        self.message = SimpleNamespace(edit=AsyncMock())
        self.add_item(discord.ui.Button(label="Press", custom_id="stored:press"))


def test_safe_view_timeout_disables_children_and_edits_stored_message():
    async def scenario():
        view = _StoredMessageView()
        await view.on_timeout()
        assert all(child.disabled for child in view.children)
        view.message.edit.assert_awaited_once()
        assert view.message.edit.await_args.kwargs.get("view") is view
        assert view.is_finished()

    asyncio.run(scenario())


def test_safe_view_timeout_without_message_disables_and_stops_only():
    async def scenario():
        view = LabMinigameView(42, "hash", 1, 50)
        assert getattr(view, "message", None) is None
        await view.on_timeout()  # must not raise despite having no message
        assert all(child.disabled for child in view.children)
        assert view.is_finished()

    asyncio.run(scenario())
