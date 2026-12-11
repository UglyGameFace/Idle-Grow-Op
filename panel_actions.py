"""The panel action registry: the game panel's own dispatch table.

A panel action is a plain cog method registered with
:func:`panel_action`. The hub dispatcher prefers this registry over
the discord.py command table: a registered action is invoked directly
with a :class:`~responder.GameResponder`, its cooldown enforced by
this module's own guard, and its access rules (guild-only, a guild
permission, or a custom check) declared on the registration instead
of framework decorators.

The registry exists so gameplay features stop being *commands* that
the panel borrows and become what they actually are: panel actions.
During the conversion, unconverted features keep dispatching through
the framework fallback in ``GameHubView.run_command``.

ENFORCEMENT NOTE (finding D14): the panel path never runs the
discord.py invocation pipeline — no ``cog_check``, no command checks,
no framework cooldowns. A ``@commands.cooldown`` / ``@commands.check``
decorator on a handler is silently ignored for panel presses. The
registration fields declared here (``cooldown``, ``guild_only``,
``permission``, ``check``) are the ONLY enforcement on the panel path,
so every registration must declare the limits it needs.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from responder import GameResponder

# Bucket kinds mirror the discord.py BucketType semantics of the
# cooldowns being replaced: the bucket key is the user, the guild,
# the channel, or one global bucket.
BUCKET_USER = "user"
BUCKET_GUILD = "guild"
BUCKET_CHANNEL = "channel"
BUCKET_GLOBAL = "global"


@dataclass(frozen=True)
class CooldownSpec:
    """``rate`` uses per ``per`` seconds, keyed by ``bucket``."""

    rate: int
    per: float
    bucket: str = BUCKET_USER


class ActionDenied(Exception):
    """The action's access rules refused this player (the panel-native
    form of a failed check: wrong place, missing permission, or a
    custom gate said no)."""


class ActionOnCooldown(Exception):
    """Raised when a panel action's cooldown bucket is exhausted."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"retry after {retry_after:.1f}s")
        self.retry_after = retry_after


class CooldownGuard:
    """Fixed-window rate limiting with discord.py's window shape.

    A bucket's window opens on its first call; calls consume tokens
    until ``rate`` is reached, further calls raise
    :class:`ActionOnCooldown` with the time until the window resets,
    and the whole window (all tokens) resets at once when it expires.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        # key -> (window_start, tokens used, window length). The window
        # length rides along so acquire() can sweep expired windows for
        # every action, not just the one being acquired (finding D11:
        # these dicts previously only ever shrank on explicit reset()).
        self._windows: dict[tuple, tuple[float, int, float]] = {}

    def _sweep_expired(self, now: float) -> None:
        expired = [
            key
            for key, (window_start, _used, per) in self._windows.items()
            if now - window_start >= per
        ]
        for key in expired:
            del self._windows[key]

    @staticmethod
    def _key(
        action: str,
        spec: CooldownSpec,
        *,
        user_id: int,
        guild_id: int | None,
        channel_id: int | None,
    ) -> tuple:
        if spec.bucket == BUCKET_USER:
            return (action, "user", user_id)
        if spec.bucket == BUCKET_GUILD:
            return (action, "guild", guild_id or 0)
        if spec.bucket == BUCKET_CHANNEL:
            return (action, "channel", channel_id or 0)
        return (action, "global", 0)

    def acquire(
        self,
        action: str,
        spec: CooldownSpec,
        *,
        user_id: int,
        guild_id: int | None,
        channel_id: int | None,
    ) -> None:
        key = self._key(
            action, spec, user_id=user_id, guild_id=guild_id, channel_id=channel_id
        )
        now = self._clock()
        self._sweep_expired(now)
        entry = self._windows.get(key)
        window_start, used = (now, 0) if entry is None else entry[:2]
        if used >= spec.rate:
            raise ActionOnCooldown(spec.per - (now - window_start))
        self._windows[key] = (window_start, used + 1, spec.per)

    def reset(
        self,
        action: str,
        spec: CooldownSpec,
        *,
        user_id: int,
        guild_id: int | None,
        channel_id: int | None,
    ) -> None:
        """Refund the bucket (the panel-action form of reset_cooldown)."""
        key = self._key(
            action, spec, user_id=user_id, guild_id=guild_id, channel_id=channel_id
        )
        self._windows.pop(key, None)


#: The one guard the live dispatcher enforces with.
GUARD = CooldownGuard()


@dataclass
class PanelAction:
    """One panel-routed feature, described without the framework."""

    name: str
    cog_name: str
    handler: Callable[..., Awaitable[Any]]
    cooldown: CooldownSpec | None = None
    guild_only: bool = False
    # A discord.py permission attribute the author must hold in the
    # guild (e.g. "manage_guild"), replacing @commands.has_permissions.
    permission: str | None = None
    # Optional extra gate, replacing @commands.check predicates.
    check: Callable[[GameResponder], bool] | None = None


PANEL_ACTIONS: dict[str, PanelAction] = {}


def panel_action(
    name: str,
    *,
    cog: str,
    cooldown: CooldownSpec | None = None,
    guild_only: bool = False,
    permission: str | None = None,
    check: Callable[[GameResponder], bool] | None = None,
):
    """Register a cog method as a panel action under ``name``.

    The decorated function is returned unchanged, so during the
    conversion a method can carry both this and its framework
    decorator; the registry path wins at dispatch time.
    """

    def decorator(fn):
        PANEL_ACTIONS[name] = PanelAction(
            name=name,
            cog_name=cog,
            handler=fn,
            cooldown=cooldown,
            guild_only=guild_only,
            permission=permission,
            check=check,
        )
        return fn

    return decorator
