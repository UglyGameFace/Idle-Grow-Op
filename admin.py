import asyncio
import os
import sys

import discord
from discord.ext import commands

from economy_integrity import require_positive_amount
from persistence_context import require_guild_id
from scoped_database import reset_gameplay_profile
from utils import inv_add
from world_modes import resolve_game_scope


class Admin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_check(self, ctx):
        """Only allow the bot owner to use these commands."""
        return await self.bot.is_owner(ctx.author)

    @commands.command(hidden=True)
    async def sync(self, ctx):
        """Sync slash commands."""
        msg = await ctx.send("⚙️ Syncing commands...")
        try:
            synced = await self.bot.sync_public_commands()
            await msg.edit(content=f"✅ **Synced {len(synced)} slash commands.**")
        except Exception as exc:
            await msg.edit(content=f"❌ Sync failed: {exc}")

    @commands.command(hidden=True)
    async def reload(self, ctx, extension):
        """Reload a canonical root extension, such as ``!reload farming``."""
        extension_name = extension.removeprefix("cogs.").strip()
        if extension_name not in getattr(self.bot, "extensions", {}):
            return await ctx.send(f"❌ Unknown or unloaded extension: `{extension_name}`")

        try:
            await self.bot.reload_extension(extension_name)
            await ctx.send(f"✅ Reloaded `{extension_name}`")
        except Exception as exc:
            await ctx.send(f"❌ Error: {exc}")

    @commands.command(hidden=True)
    async def restart(self, ctx):
        """Restart the bot process."""
        await ctx.send("👋 Restarting...")
        os.execv(sys.executable, [sys.executable, *sys.argv])

    @commands.command(hidden=True)
    async def backup(self, ctx):
        """Flush all currently dirty scoped records."""
        result = await self.bot.db.flush()
        await ctx.send(f"💾 **Saved {result.saved_count} dirty record(s).**")

    @commands.command(hidden=True)
    async def snapshot(self, ctx):
        """Write a full data snapshot export now (owner only)."""
        from data_export import write_snapshot

        try:
            path = await write_snapshot(self.bot.db, force=True)
        except Exception as exc:
            return await ctx.send(f"❌ Snapshot failed: {exc}")
        size_kb = max(1, round(path.stat().st_size / 1024))
        await ctx.send(
            f"📦 **Snapshot written:** `{path.name}` ({size_kb} KB) in the app's "
            "`backups/` folder — included in Discloud backups."
        )

    @commands.command(name="setmoney", hidden=True)
    async def setmoney(self, ctx, target: discord.User, amount: int):
        """Set a user's cash balance in the current server."""
        if amount < 0:
            return await ctx.send("❌ Balance cannot be negative.")

        guild_id = require_guild_id(ctx)
        scope = await resolve_game_scope(self.bot.db, guild_id, target.id)
        async with self.bot.db.scope_lock(scope.scope_id):
            profile = await self.bot.db.get_profile(scope.scope_id, target.id)
            profile["grams"] = int(amount)
            self.bot.db.mark_profile_dirty(scope.scope_id, target.id)
        await ctx.send(f"✅ Set {target.name}'s balance to **${amount:,}** in {scope.label}.")

    @commands.command(name="giveitem", hidden=True)
    async def giveitem(self, ctx, target: discord.User, item_name: str, amount: int = 1):
        """Spawn a positive quantity of items in the current server."""
        try:
            quantity = require_positive_amount(amount)
        except ValueError:
            return await ctx.send("❌ Item amount must be a positive integer.")

        clean_name = item_name.lower().strip()
        if not clean_name:
            return await ctx.send("❌ Item name cannot be empty.")

        guild_id = require_guild_id(ctx)
        scope = await resolve_game_scope(self.bot.db, guild_id, target.id)
        async with self.bot.db.scope_lock(scope.scope_id):
            profile = await self.bot.db.get_profile(scope.scope_id, target.id)
            inv_add(profile, clean_name, quantity)
            self.bot.db.mark_profile_dirty(scope.scope_id, target.id)
        await ctx.send(f"✅ Gave **x{quantity} {clean_name}** to {target.name} in {scope.label}.")

    @commands.command(name="setlevel", hidden=True)
    async def setlevel(self, ctx, target: discord.User, level: int):
        """Set a user's local level to one or higher."""
        try:
            validated_level = require_positive_amount(level)
        except ValueError:
            return await ctx.send("❌ Level must be a positive integer.")

        guild_id = require_guild_id(ctx)
        scope = await resolve_game_scope(self.bot.db, guild_id, target.id)
        async with self.bot.db.scope_lock(scope.scope_id):
            profile = await self.bot.db.get_profile(scope.scope_id, target.id)
            profile["level"] = validated_level
            profile["xp"] = 0
            self.bot.db.mark_profile_dirty(scope.scope_id, target.id)
        await ctx.send(f"✅ Set {target.name}'s level to **{validated_level}** in {scope.label}.")

    @commands.command(name="wipeuser", hidden=True)
    async def wipeuser(self, ctx, target: discord.User):
        """Reset gameplay in the user's active save while preserving preferences."""
        guild_id = require_guild_id(ctx)
        scope = await resolve_game_scope(self.bot.db, guild_id, target.id)
        await ctx.send(
            f"⚠️ **WARNING:** Wipe {target.name}'s **{scope.label}** profile? Type `yes`."
        )

        def check(message):
            return (
                message.author == ctx.author
                and message.channel == ctx.channel
                and message.content.lower() == "yes"
            )

        try:
            await self.bot.wait_for("message", timeout=15.0, check=check)
        except asyncio.TimeoutError:
            return await ctx.send("❌ Cancelled.")

        async with self.bot.db.scope_lock(scope.scope_id):
            profile = await self.bot.db.get_profile(scope.scope_id, target.id)
            reset_gameplay_profile(profile)
            self.bot.db.mark_profile_dirty(scope.scope_id, target.id)
        await ctx.send(f"💀 **Wiped {target.name}'s {scope.label} profile.**")

    @commands.command(name="announce", hidden=True)
    async def announce(self, ctx, channel: discord.TextChannel, *, message):
        """Make the bot say something."""
        await channel.send(message)
        await ctx.message.add_reaction("✅")


    @commands.command(name="heistset", hidden=True)
    async def heistset(self, ctx, mode: str = "add"):
        """Allow or block heists in the current channel (owner tool).

        Relocated from the Crime cog in the panel conversion: channel
        configuration is an operator surface, not a player action, so
        it lives with the other owner maintenance commands. Behavior
        is unchanged from the old /heistset.
        """
        guild_id = require_guild_id(ctx)
        clean_mode = (mode or "list").lower().strip()
        async with self.bot.db.scope_lock(guild_id):
            world = await self.bot.db.get_world(guild_id)
            channels = set(world.get("heist_channels", []))
            channel_id = int(ctx.channel.id)
            changed = False
            if clean_mode in ("add", "allow", "+"):
                channels.add(channel_id)
                changed = True
            elif clean_mode in ("remove", "deny", "-", "del"):
                channels.discard(channel_id)
                changed = True
            if changed:
                world["heist_channels"] = sorted(channels)
                self.bot.db.mark_world_dirty(guild_id)

        if clean_mode in ("add", "allow", "+"):
            await ctx.send(f"✅ Heists allowed in {ctx.channel.mention}")
        elif clean_mode in ("remove", "deny", "-", "del"):
            await ctx.send(f"✅ Heists blocked in {ctx.channel.mention}")
        else:
            names = []
            for channel_id in sorted(channels):
                channel = ctx.guild.get_channel(channel_id)
                names.append(channel.mention if channel else str(channel_id))
            message = "🏦 **Heist Channels:** " + ", ".join(names) if names else "✅ Heists allowed everywhere (default)."
            await ctx.send(message)


async def setup(bot):
    await bot.add_cog(Admin(bot))
