"""Static game catalogs for Idle Grow Op.

Pure data: no imports, no Discord types, no side effects. Every strain in
GROWTH_CYCLES must have a matching seed in SHOP_ITEMS (same level_req) so
no strain is unobtainable; tests/test_game_data_contract.py enforces it.
"""

POT_UPGRADE_LIMITS = {"clay pot": 3, "plastic pot": 5, "smart pot": 10}

WEATHER_TYPES = {
    "Sunny ☀️": {"growth": 1.15, "price": 1.10},
    "Rainy 🌧️": {"growth": 1.00, "price": 0.90},
    "Heatwave 🔥": {"growth": 1.30, "price": 1.20},
    "Cloudy ☁️": {"growth": 1.05, "price": 1.00},
    "Misty 🌫️": {"growth": 0.90, "price": 1.05},
    "Windy 💨": {"growth": 0.95, "price": 0.95},
    "420 Day 🍁": {"growth": 2.00, "price": 2.00},
    "Harvest Moon 🌕": {"growth": 1.50, "price": 1.50},
}

GROWTH_CYCLES = {
    "schwag": {"time": 300, "base_value": 15, "yield": (5, 10), "level_req": 1, "genetics": ["Indica"], "display_name": "Schwag"},
    "mexican brick": {"time": 600, "base_value": 20, "yield": (8, 12), "level_req": 1, "genetics": ["Sativa"], "display_name": "Mexican Brick"},
    "purple haze": {"time": 1800, "base_value": 60, "yield": (10, 20), "level_req": 3, "genetics": ["Sativa"], "display_name": "Purple Haze"},
    "sour diesel": {"time": 3600, "base_value": 125, "yield": (15, 30), "level_req": 5, "genetics": ["Sativa"], "display_name": "Sour Diesel"},
    "granddaddy purp": {"time": 5400, "base_value": 165, "yield": (20, 35), "level_req": 7, "genetics": ["Indica"], "display_name": "Granddaddy Purp"},
    "og kush": {"time": 7200, "base_value": 250, "yield": (20, 40), "level_req": 10, "genetics": ["Indica"], "display_name": "OG Kush"},
    "blue dream": {"time": 14400, "base_value": 500, "yield": (30, 60), "level_req": 15, "genetics": ["Hybrid"], "display_name": "Blue Dream"},
    "girl scout cookies": {"time": 18000, "base_value": 600, "yield": (35, 70), "level_req": 18, "genetics": ["Hybrid"], "display_name": "GSC"},
    "white widow": {"time": 28800, "base_value": 1000, "yield": (50, 100), "level_req": 20, "genetics": ["Indica"], "display_name": "White Widow"},
    "alaskan thunder f*ck": {"time": 30000, "base_value": 1100, "yield": (55, 110), "level_req": 22, "genetics": ["Sativa"], "display_name": "ATF"},
    "gelato": {"time": 21600, "base_value": 1140, "yield": (40, 80), "level_req": 25, "genetics": ["Hybrid"], "display_name": "Gelato #33"},
    "zkittlez": {"time": 32400, "base_value": 1200, "yield": (60, 120), "level_req": 30, "genetics": ["Indica"], "display_name": "Zkittlez"},
    "mac 1": {"time": 43200, "base_value": 2000, "yield": (80, 160), "level_req": 40, "genetics": ["Hybrid"], "display_name": "MAC 1"},
    "donny burger": {"time": 50000, "base_value": 2500, "yield": (100, 200), "level_req": 45, "genetics": ["Indica", "GMO"], "display_name": "Donny Burger"},
    "durban poison": {"time": 55000, "base_value": 2800, "yield": (110, 220), "level_req": 50, "genetics": ["Sativa", "Landrace"], "display_name": "Durban Poison"},
}

SLOTS_SYMBOLS = ["🍒", "🍋", "🍇", "💎", "7️⃣"]
SLOTS_PAYOUTS = {"🍒": 2.0, "🍋": 3.0, "🍇": 5.0, "💎": 10.0, "7️⃣": 25.0}
GAMBLE_CONFIG = {
    "dice_min": 100,
    "dice_max": 50000,
    "slots_min": 50,
    "slots_max": 10000,
    "blackjack_min": 200,
    "blackjack_max": 25000,
}

SHOP_ITEMS = {
    "schwag seed": {"type": "seed", "cost": 15, "description": "Grow Schwag. Low yield, low risk.", "level_req": 1},
    "mexican brick seed": {"type": "seed", "cost": 30, "description": "Classic brick weed seeds.", "level_req": 1},
    "purple haze seed": {"type": "seed", "cost": 200, "description": "Legendary sativa strain.", "level_req": 3},
    "sour diesel seed": {"type": "seed", "cost": 500, "description": "Pungent, fast-acting sativa.", "level_req": 5},
    "granddaddy purp seed": {"type": "seed", "cost": 800, "description": "Deep purple indica.", "level_req": 7},
    "og kush seed": {"type": "seed", "cost": 1200, "description": "The backbone of West Coast cannabis.", "level_req": 10},
    "blue dream seed": {"type": "seed", "cost": 2500, "description": "High yielding hybrid.", "level_req": 15},
    "girl scout cookies seed": {"type": "seed", "cost": 3000, "description": "Sweet, potent hybrid classic.", "level_req": 18},
    "white widow seed": {"type": "seed", "cost": 5000, "description": "Potent crystal-covered buds.", "level_req": 20},
    "alaskan thunder f*ck seed": {"type": "seed", "cost": 5500, "description": "Hard-hitting Alaskan sativa.", "level_req": 22},
    "gelato seed": {"type": "seed", "cost": 3750, "description": "Dessert-sweet Gelato #33 genetics.", "level_req": 25},
    "zkittlez seed": {"type": "seed", "cost": 6000, "description": "Candy-fruity indica favorite.", "level_req": 30},
    "mac 1 seed": {"type": "seed", "cost": 10000, "description": "Miracle Alien Cookies, top-shelf hybrid.", "level_req": 40},
    "donny burger seed": {"type": "seed", "cost": 12500, "description": "Savory GMO-line indica heavyweight.", "level_req": 45},
    "durban poison seed": {"type": "seed", "cost": 14000, "description": "Pure South African landrace sativa.", "level_req": 50},
    "clay pot": {"type": "pot_upgrade", "cost": 500, "description": "Increases max pot capacity by 1 (Limit 3).", "level_req": 1},
    "plastic pot": {"type": "pot_upgrade", "cost": 2000, "description": "Increases max pot capacity by 1 (Limit 5).", "level_req": 5},
    "smart pot": {"type": "pot_upgrade", "cost": 10000, "description": "Increases max pot capacity by 1 (Limit 10).", "level_req": 15},
    "nutes": {"type": "tool", "cost": 100, "description": "Cuts plant grow time by 50% while owned.", "level_req": 1},
    "lights": {"type": "equipment", "cost": 1500, "description": "Cuts plant grow time by 10% while owned.", "level_req": 3},
    "led lights": {"type": "equipment", "cost": 5000, "description": "Cuts grow time by 20% and adds +50% harvest yield.", "level_req": 10},
    "hydroponic": {"type": "equipment", "cost": 15000, "description": "Adds +100% harvest yield.", "level_req": 20},
    "bho setup": {"type": "tool", "cost": 3000, "description": "Required to make Wax and Shatter.", "level_req": 5},
    "rosin press": {"type": "tool", "cost": 12000, "description": "Required to make Rosin and Live Resin.", "level_req": 15},
    "lockpick": {"type": "tool", "cost": 150, "description": "Adds +10 percentage points to robbery success chance.", "level_req": 1},
    "cam": {"type": "defense", "cost": 2000, "description": "Cuts an attacker's robbery success chance by 15 percentage points.", "level_req": 5},
    "dog": {"type": "defense", "cost": 5000, "description": "Cuts an attacker's robbery success chance by 25 percentage points.", "level_req": 8},
    "pager": {"type": "tool", "cost": 2500, "description": "+20% Daily Rewards.", "level_req": 5},
    "lawyer": {"type": "tool", "cost": 50000, "description": "Reduces jail time by 25%.", "level_req": 30},
    "grow crew": {"type": "automation", "cost": 75000, "description": "Hires a crew that harvests ready plants, replants the same strains from your seed stash, and collects finished lab batches while you're away. Toggle with /automation.", "level_req": 25},
}

CONCENTRATE_TYPES = {
    "hash": {"level_req": 3, "req_item": None, "yield_ratio": 0.20, "value_mult": 2.0, "premium": 1.1},
    "wax": {"level_req": 8, "req_item": "bho setup", "yield_ratio": 0.15, "value_mult": 3.5, "premium": 1.15},
    "shatter": {"level_req": 15, "req_item": "bho setup", "yield_ratio": 0.12, "value_mult": 4.5, "premium": 1.2},
    "rosin": {"level_req": 20, "req_item": "rosin press", "yield_ratio": 0.18, "value_mult": 5.0, "premium": 1.25},
    "live resin": {"level_req": 30, "req_item": "rosin press", "yield_ratio": 0.10, "value_mult": 7.0, "premium": 1.35},
    "diamonds": {"level_req": 50, "req_item": "rosin press", "yield_ratio": 0.05, "value_mult": 12.0, "premium": 1.5},
}

SPECIAL_EVENTS = {
    "MARKET_BOOM": {
        "name": "Market Boom",
        "duration": 7200,
        "effect": "market_multiplier",
        "multiplier": 1.5,
    },
    "MARKET_CRASH": {
        "name": "Market Crash",
        "duration": 3600,
        "effect": "market_multiplier",
        "multiplier": 0.6,
    },
}
