import logging
import time

import discord


logger = logging.getLogger(__name__)


from game_data import GROWTH_CYCLES, WEATHER_TYPES


def _norm_item_key(key):
    return str(key or "").lower().strip().replace("_", " ")


def normalize_profile_inventory(user) -> bool:
    """Merge a legacy ``inventory`` name list into the ``items`` count map.

    Pre-``items`` profiles stored one list entry per physical item. The
    scoped database manager runs this once when such a profile is loaded:
    every list entry is added to ``items`` (never dropped, even when an
    ``items`` map already exists) and the legacy key is removed. Returns
    True when the profile was changed.
    """

    raw = user.get("inventory")
    if not isinstance(raw, list):
        return False
    items = user.get("items")
    if not isinstance(items, dict):
        items = {}
        user["items"] = items
    for entry in raw:
        normalized = _norm_item_key(entry)
        if normalized:
            items[normalized] = int(items.get(normalized) or 0) + 1
    user.pop("inventory", None)
    return True


def _inv_dict(user):
    current = user.get("items")
    if isinstance(current, dict):
        return current
    inventory = {}
    user["items"] = inventory
    return inventory


def inv_get(user, key):
    return int(_inv_dict(user).get(_norm_item_key(key), 0))


def has_item(user, key):
    return inv_get(user, key) > 0


def inv_add(user, key, amount=1):
    inventory = _inv_dict(user)
    normalized = _norm_item_key(key)
    inventory[normalized] = inventory.get(normalized, 0) + amount


def inv_take(user, key, amount=1):
    inventory = _inv_dict(user)
    normalized = _norm_item_key(key)
    current = inventory.get(normalized, 0)
    if current < amount:
        return False
    inventory[normalized] = current - amount
    if inventory[normalized] <= 0:
        inventory.pop(normalized, None)
    return True


def add_heat(user, delta):
    current = int(user.get("heat", 0) or 0)
    user["heat"] = max(0, min(100, current + int(delta)))


def jail_left_seconds(user):
    return max(0, int(user.get("jail_until", 0) or 0) - int(time.time()))


async def jail_guard(ctx, user, cmd_name="action"):
    left = jail_left_seconds(user)
    if left > 0:
        minutes, seconds = divmod(left, 60)
        await ctx.send(f"🚔 **Jailed!** Wait {int(minutes)}m {int(seconds)}s.")
        return True
    return False


def get_plant_grow_time(user, world, plant):
    strain_key = _norm_item_key(plant.get("strain", "schwag"))
    info = GROWTH_CYCLES.get(strain_key, {})
    base = float(info.get("time", 300))
    if has_item(user, "led lights"):
        base *= 0.80
    elif has_item(user, "lights"):
        base *= 0.90
    if has_item(user, "nutes"):
        base *= 0.50

    weather_name = str((world or {}).get("weather", "") or "")
    growth_speed = float(WEATHER_TYPES.get(weather_name, {}).get("growth", 1.0) or 1.0)
    if growth_speed > 0:
        base /= growth_speed

    return int(max(60, base))



def _shop_price(item):
    return int(item.get("price", item.get("cost", 0)) or 0)


def discord_relative_time(timestamp):
    return f"<t:{int(timestamp)}:R>"


class SafeView(discord.ui.View):
    async def on_timeout(self):
        # Disable everything so an expired panel cannot look alive
        # (audit C3). Subclasses that stored their message get it edited
        # to show the disabled state, mirroring ShopView; subclasses
        # without a stored message (LabMinigameView — its caller loop
        # owns and edits the message) are only disabled and stopped.
        for child in self.children:
            child.disabled = True
        message = getattr(self, "message", None)
        if message is not None:
            try:
                await message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()

    async def on_error(self, interaction, error, item):
        logger.error("UI Error: %s", error)
