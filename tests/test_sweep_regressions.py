"""Regressions from the post-#134 full action sweep (2026-12-15).

1. Grow Crew rebuy burned $75,000. The shop embed already told the
   player "✅ Already owned" for automation items, but the purchase
   path's already-owned check only covered equipment/tool/defense —
   and "grow crew" is the game's one automation-type item — so buying
   it a second time charged the full $75,000 again for nothing.

2. The lab page's "Lab Status" button did not show any status. It
   fell through to the generic dispatch with no arguments, silently
   starting the extraction minigame with the handler's hard-coded
   defaults (Shatter, 10g) and ignoring the concentrate picker above
   it. The button is now labeled "Extraction Minigame" and passes the
   picked concentrate through.
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from economy import Economy
from game_hub import GameHubView


class _MemoryDatabase:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.dirty = []

    def scope_lock(self, scope_id):
        return self.lock

    def account_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.append((scope_id, user_id))


def test_grow_crew_second_purchase_is_refused_without_charge():
    async def scenario():
        cog = Economy(SimpleNamespace(db=_MemoryDatabase()))
        scope = SimpleNamespace(scope_id=123)
        user = {"grams": 1_000_000, "level": 50, "items": {}, "stats": {}}

        ok, _msg = await cog._purchase_item(scope, user, 42, "grow crew")
        assert ok is True
        # (The first buy also pays out achievement rewards, so compare
        # the second buy against the post-first-buy balance, not a
        # hand-computed figure.)
        after_first = user["grams"]
        assert after_first < 1_000_000

        ok, msg = await cog._purchase_item(scope, user, 42, "grow crew")
        assert ok is False
        assert "already own" in msg.lower()
        # The refusal must not charge the player a second time.
        assert user["grams"] == after_first

    asyncio.run(scenario())


def test_lab_page_button_is_the_minigame_and_uses_the_picked_concentrate():
    profile = {
        "grams": 500,
        "level": 50,
        "xp": 0,
        "plants": [],
        "items": {},
        "processing_queue": [],
    }
    view = GameHubView(SimpleNamespace(), 42, 123, page="lab")
    from world_modes import GameScope, MODE_SERVER, POLICY_SERVER

    scope = GameScope(
        guild_id=123,
        user_id=42,
        policy=POLICY_SERVER,
        mode=MODE_SERVER,
        scope_id=123,
        selection_explicit=True,
    )
    view.rebuild(scope, profile, {})

    labels = {getattr(item, "label", None) for item in view.children}
    assert "Extraction Minigame" in labels
    assert "Lab Status" not in labels

    async def scenario():
        view.selected_concentrate = "wax"
        view.run_command = AsyncMock()
        interaction = SimpleNamespace(
            response=SimpleNamespace(is_done=lambda: True),
        )
        await view.handle_action(interaction, "lab")
        view.run_command.assert_awaited_once_with(
            interaction, "lab", conc_type="wax", amount=10
        )

    asyncio.run(scenario())
