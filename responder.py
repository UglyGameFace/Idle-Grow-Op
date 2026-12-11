from __future__ import annotations


import discord
from discord.ext import commands


class GameResponder:
    """The narrow interface game commands use to talk back to a player.

    A hub-routed command callback receives one of these, built from the
    button/modal interaction that triggered it. This is deliberately *not*
    a ``commands.Context`` and does not imitate one: it carries only what
    the callbacks actually use — ``bot``, ``author``, ``guild``,
    ``channel``, ``interaction``, ``command``, :meth:`send`, and
    :meth:`reset_cooldown` — so no callback can silently depend on Context
    behavior (a message, a prefix, an invoke pipeline) that a component
    interaction cannot honestly provide.

    ``from_context`` wraps a real Context for typed/slash invocation so a
    callback can convert once at entry and use this same surface either
    way.
    """

    def __init__(
        self,
        bot: commands.Bot,
        interaction: discord.Interaction,
        command: commands.Command | None = None,
    ) -> None:
        self.bot = bot
        self.interaction = interaction
        self.author = interaction.user
        self.guild = interaction.guild
        self.channel = interaction.channel
        self.command = command
        self._context: commands.Context | None = None
        # Set by the panel dispatcher for registry actions: refunds the
        # action's own cooldown bucket on reset_cooldown().
        self._panel_reset = None

    @classmethod
    def from_context(cls, ctx: commands.Context) -> "GameResponder":
        if isinstance(ctx, GameResponder):
            return ctx
        responder = cls.__new__(cls)
        responder.bot = getattr(ctx, "bot", None)
        responder.interaction = getattr(ctx, "interaction", None)
        responder.author = getattr(ctx, "author", None)
        responder.guild = getattr(ctx, "guild", None)
        responder.channel = getattr(ctx, "channel", None)
        responder.command = getattr(ctx, "command", None)
        responder._context = ctx
        responder._panel_reset = None
        return responder

    @property
    def defer(self):
        """The wrapped Context's ``defer`` when this responder wraps a real
        invocation, else ``None``. Callbacks that acknowledge a slash
        launch before doing slow work probe for a callable ``defer``; on
        the hub path the dispatcher has already deferred the component
        interaction, so there is nothing to acknowledge and this stays
        ``None`` — exactly what the old adapter presented."""
        if self._context is None:
            return None
        return self._context.defer

    async def send(self, content: str | None = None, **kwargs):
        if self._context is not None:
            # Forward content positionally when present and omit it when
            # not, exactly as the callback expressed it.
            if content is None:
                return await self._context.send(**kwargs)
            return await self._context.send(content, **kwargs)
        # Unlike editing an existing message, webhook sends reject view=None.
        # Some routed commands (such as /world-mode without player choices)
        # legitimately pass None to mean "no components". Omit that argument
        # for both response paths, but preserve any actual interactive View.
        if kwargs.get("view", discord.utils.MISSING) is None:
            kwargs.pop("view")
        kwargs["ephemeral"] = True
        if not self.interaction.response.is_done():
            await self.interaction.response.send_message(content=content, **kwargs)
            return await self.interaction.original_response()
        return await self.interaction.followup.send(
            content=content,
            wait=True,
            **kwargs,
        )


    def reset_cooldown(self) -> None:
        """Refund the owning command's cooldown (e.g. a robbery target who
        turned out too poor to rob should not eat the robber's cooldown)."""
        if self._context is not None:
            if self._context.command is not None:
                self._context.command.reset_cooldown(self._context)
            return
        # The panel refund is checked before the command fallback: the
        # dispatcher's reset is the refund this responder was built for,
        # while the command path below would hand the command this
        # responder where a Context is expected (audit C7).
        if self._panel_reset is not None:
            self._panel_reset()
            return
        if self.command is not None:
            self.command.reset_cooldown(self)
