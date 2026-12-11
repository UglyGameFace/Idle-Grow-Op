"""Shared scoped-persistence contract constants and key mapping.

These values describe the PostgreSQL schema installed by ``migrations/``
and are shared by the Neon backend and the scoped database manager.
They live in their own module so no backend has to import another
backend just to share the contract.
"""

from persistence_scope import (
    GLOBAL_ACCOUNT_PREFIX,
    GUILD_PROFILE_PREFIX,
    GUILD_WORLD_PREFIX,
    RecordKey,
)


REQUIRED_SCHEMA_VERSION = "006_grams_nonnegative_check"
ATOMIC_SAVE_RPC = "idle_grow_save_scoped_records"
BALANCE_EVENTS_TABLE = "balance_events"
BALANCE_EVENT_COLUMNS = {
    "id", "guild_id", "user_id", "delta_grams", "delta_cash",
    "reason", "grams_after", "cash_after", "created_at",
}
NOTIFICATION_BATCH_RPC = "idle_grow_list_notification_candidates"
CASINO_PROFIT_METRICS = {
    "casino_total_profit",
    "coinflip_profit",
    "slots_profit",
    "blackjack_profit",
    "dice_profit",
    "roulette_profit",
    "hilo_profit",
    "rps_profit",
    "crash_profit",
    "wheel_profit",
    "cups_profit",
    "keno_profit",
}


def table_and_filters(key: RecordKey) -> tuple[str, dict[str, int]]:
    """Map a scoped record key to its table and identity column filters."""

    if key.kind == GLOBAL_ACCOUNT_PREFIX and key.user_id:
        return "global_accounts", {"user_id": int(key.user_id)}
    if key.kind == GUILD_PROFILE_PREFIX and key.guild_id and key.user_id:
        return "guild_profiles", {
            "guild_id": int(key.guild_id),
            "user_id": int(key.user_id),
        }
    if key.kind == GUILD_WORLD_PREFIX and key.guild_id:
        return "guild_worlds", {"guild_id": int(key.guild_id)}
    raise ValueError("unsupported or incomplete record key")
