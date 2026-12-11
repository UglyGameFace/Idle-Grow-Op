"""Audit finding D16: the shop "All Items" view must not truncate.

ShopItemSelect sliced items[:25] over a 30-entry catalog, silently
dropping the last 5 items from the All view. The select now pages at
25 with visible Prev/Next controls and a placeholder that names the
page; category views are unchanged (they fit on one page).
"""

from types import SimpleNamespace

from economy import SHOP_PAGE_SIZE, ShopItemSelect, ShopView
from game_data import SHOP_ITEMS


def _profile():
    return {"grams": 100_000, "level": 99, "items": {}}


def _view(category="all"):
    view = ShopView(SimpleNamespace(), 42, 123, category=category)
    view.rebuild(_profile())
    return view


def _item_select(view):
    return next(c for c in view.children if isinstance(c, ShopItemSelect))


def _button(view, custom_id):
    return next(c for c in view.children if getattr(c, "custom_id", None) == custom_id)


def test_all_items_reachable_across_pages():
    view = _view("all")
    assert view.item_page_count() == 2

    seen = []
    for page in range(view.item_page_count()):
        view.item_page = page
        view.rebuild(_profile())
        seen.extend(o.value for o in _item_select(view).options)

    assert sorted(seen) == sorted(SHOP_ITEMS)
    assert len(seen) == len(set(seen)) == len(SHOP_ITEMS) == 30
    # The previously dropped tail is on page 2.
    view.item_page = 1
    view.rebuild(_profile())
    page_two = {o.value for o in _item_select(view).options}
    assert {"cam", "dog", "pager", "lawyer", "grow crew"} <= page_two


def test_paging_is_visible_and_bounds_disable_buttons():
    view = _view("all")
    select = _item_select(view)
    assert "page 1 of 2" in select.placeholder
    assert _button(view, "shop:prev").disabled is True
    assert _button(view, "shop:next").disabled is False

    view.item_page = 1
    view.rebuild(_profile())
    select = _item_select(view)
    assert "page 2 of 2" in select.placeholder
    assert _button(view, "shop:prev").disabled is False
    assert _button(view, "shop:next").disabled is True


def test_category_views_unchanged_single_page():
    view = _view("seeds")
    assert view.item_page_count() == 1
    select = _item_select(view)
    assert "page" not in (select.placeholder or "")
    values = {o.value for o in select.options}
    expected = {
        name for name, item in SHOP_ITEMS.items() if "seed" in str(item.get("type", ""))
    }
    assert values == expected
    assert len(values) <= SHOP_PAGE_SIZE
    assert _button(view, "shop:prev").disabled is True
    assert _button(view, "shop:next").disabled is True
