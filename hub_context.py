from __future__ import annotations

from types import SimpleNamespace

import discord
from discord.ext import commands


class HubInteractionContext:
    """Restricted Context adapter used only by allow-listed player actions."""

    def __init__(
        self,
        bot: commands.Bot,
        interaction: discord.Interaction,
        command: commands.Command,
    ) -> None:
        self.bot = bot
        self.interaction = interaction
        self.author = interaction.user
        self.guild = interaction.guild
        self.channel = interaction.channel
        self.command = command
        self.message = interaction.message or SimpleNamespace(
            created_at=interaction.created_at,
            edited_at=None,
        )

    async def send(self, content: str | None = None, **kwargs):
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
