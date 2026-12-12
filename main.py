import asyncio
import hashlib
import json
import logging
import os
import platform
import signal
import traceback
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from guild_config import ERROR_LOG_CHANNEL_KEY, WORLD_SETTINGS_KEY
from neon_scoped_backend import NeonScopedBackend
from persistence_bootstrap import build_scoped_database
from persistence_context import GuildContextRequired


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger(__name__)

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

GAME_EXTENSIONS = (
    "admin",
    "ai",
    "automation",
    "crime",
    "economy",
    "farming",
    "gambling",
    "game_hub",
    "lab",
    "notification_preferences",
    "onboarding",
    "progression",
    "profile_signatures",
    "sesh",
    "setup",
    "social",
    "tasks",
    "world_modes",
)

COMMAND_SYNC_ATTEMPTS = 3
COMMAND_SYNC_RETRY_SECONDS = 5
# Hash of the last tree a successful sync published, kept in a small
# state record next to the snapshots. A boot whose pruned tree hashes
# to the same value skips the sync entirely (finding D17): syncing an
# unchanged tree on every boot — up to COMMAND_SYNC_ATTEMPTS calls per
# boot in a crash loop — burns Discord's daily registration budget
# for nothing.
COMMAND_SYNC_STATE_PATH = (
    Path(__file__).resolve().parent / "backups" / "command-sync-state.json"
)


def _command_tree_hash(commands, tree=None) -> str:
    """Stable hash of the pruned tree's publishable payloads.

    Real app_commands payloads come from ``Command.to_dict(tree)`` —
    in discord.py 2.7.1 that method *requires* the tree argument.
    Anything that cannot produce a payload dict falls back to its
    name/description pair so hashing never breaks the sync path.
    """
    payloads = []
    for command in commands:
        payload = None
        to_dict = getattr(command, "to_dict", None)
        if callable(to_dict):
            try:
                payload = to_dict(tree) if tree is not None else to_dict()
            except (TypeError, AttributeError):
                try:
                    payload = to_dict()
                except (TypeError, AttributeError):
                    payload = None
        if not isinstance(payload, dict):
            payload = {
                "name": getattr(command, "name", ""),
                "description": getattr(command, "description", ""),
            }
        payloads.append(payload)
    blob = json.dumps(payloads, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _stored_command_tree_hash() -> str | None:
    try:
        data = json.loads(COMMAND_SYNC_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("tree_hash") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def _store_command_tree_hash(tree_hash: str) -> None:
    try:
        COMMAND_SYNC_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        COMMAND_SYNC_STATE_PATH.write_text(
            json.dumps({"tree_hash": tree_hash}), encoding="utf-8"
        )
    except OSError:
        logger.warning(
            "Could not persist the command-sync state; the next boot will sync again",
            exc_info=True,
        )
# The game is button-only: /idle is the single public slash command and
# it opens the panel where everything lives. Every other command stays
# registered in the framework (the panel dispatches the same callbacks
# internally) but is pruned from the application-command tree before
# sync, so it never appears in Discord's command picker.
PUBLIC_COMMANDS = frozenset({"idle"})
REQUIRED_PUBLIC_COMMANDS = PUBLIC_COMMANDS


def prune_to_public_commands(tree: app_commands.CommandTree) -> list[str]:
    """Remove every application command except the public entry points.

    Returns the names removed. Runs after all extensions load and before
    the startup sync publishes the tree.
    """
    removed = []
    for command in list(tree.get_commands()):
        if command.name not in PUBLIC_COMMANDS:
            tree.remove_command(command.name)
            removed.append(command.name)
    return removed
STALE_PUBLIC_COMMANDS = frozenset({"sesh_setup"})


async def sync_global_commands(
    tree: app_commands.CommandTree,
) -> list[app_commands.AppCommand]:
    """Publish the public command tree: /idle only, by construction.

    Pruning happens HERE, at the single choke point every publication
    flows through, so no path — startup, an extension reload that
    re-registered its commands, an admin re-sync — can ever publish
    more than the public set.
    """
    removed = prune_to_public_commands(tree)
    if removed:
        logger.info(
            "Pruned %s application commands from the public tree; "
            "only /idle is public now",
            len(removed),
        )
    local_commands = list(tree.get_commands())
    local_names = {command.name for command in local_commands}
    if not local_names:
        raise RuntimeError("Local application-command tree is empty; refusing startup")

    missing_local = REQUIRED_PUBLIC_COMMANDS - local_names
    if missing_local:
        raise RuntimeError(
            "Required public commands were not registered locally: "
            + ", ".join(sorted(missing_local))
        )

    stale_local = STALE_PUBLIC_COMMANDS & local_names
    if stale_local:
        raise RuntimeError(
            "Stale commands remain in the local command tree: "
            + ", ".join(sorted(stale_local))
        )

    tree_hash = _command_tree_hash(local_commands, tree)
    if _stored_command_tree_hash() == tree_hash:
        logger.info(
            "Command tree unchanged since the last successful sync "
            "(hash %s); skipping sync",
            tree_hash[:12],
        )
        return local_commands

    last_error: discord.HTTPException | None = None
    for attempt in range(1, COMMAND_SYNC_ATTEMPTS + 1):
        try:
            synced = list(await tree.sync())
        except discord.HTTPException as exc:
            last_error = exc
            if attempt >= COMMAND_SYNC_ATTEMPTS:
                break
            delay = COMMAND_SYNC_RETRY_SECONDS * attempt
            logger.warning(
                "Global command sync failed on attempt %s/%s; retrying in %ss: %s",
                attempt,
                COMMAND_SYNC_ATTEMPTS,
                delay,
                exc,
            )
            await asyncio.sleep(delay)
            continue

        synced_names = {command.name for command in synced}
        if not synced_names:
            raise RuntimeError("Discord returned an empty global command set; refusing startup")

        missing_remote = local_names - synced_names
        unexpected_remote = synced_names - local_names
        if missing_remote or unexpected_remote:
            detail = []
            if missing_remote:
                detail.append("missing: " + ", ".join(sorted(missing_remote)))
            if unexpected_remote:
                detail.append("unexpected: " + ", ".join(sorted(unexpected_remote)))
            raise RuntimeError(
                "Discord sync did not publish the complete local command tree ("
                + "; ".join(detail)
                + ")"
            )

        logger.info(
            "Synced %s global application commands: %s",
            len(synced),
            ", ".join(sorted(synced_names)),
        )
        _store_command_tree_hash(tree_hash)
        return synced

    raise RuntimeError(
        f"Global application-command sync failed after {COMMAND_SYNC_ATTEMPTS} attempts"
    ) from last_error


class IdleGrowBot(commands.Bot):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.command_sync_task: asyncio.Task | None = None
        self.command_sync_succeeded: bool | None = None

    async def sync_public_commands(self) -> list[app_commands.AppCommand]:
        """Publish the public tree (/idle only) through the choke point."""
        return await sync_global_commands(self.tree)

    async def _sync_commands_background(self) -> None:
        try:
            await self.sync_public_commands()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.command_sync_succeeded = False
            logger.exception(
                "Global command sync failed after login; "
                "continuing with the Discord gateway so existing commands stay usable"
            )
            # Surface the failure through the bot's existing error
            # reporting path, not only the log (finding D17). The
            # reporter is guild-scoped; a global sync failure has no
            # guild, so it lands in the error log via that path.
            reporter = getattr(self, "report_command_error", None)
            if callable(reporter):
                try:
                    await reporter(
                        guild_id=None,
                        title="Global command sync failure",
                        description=(
                            "Command sync failed after login; the bot is "
                            "online with the previously published tree."
                        ),
                    )
                except Exception:
                    logger.exception("Failed to report the command sync failure")
        else:
            self.command_sync_succeeded = True

    async def on_message(self, message: discord.Message) -> None:
        """Typed prefix commands are owner-only maintenance tools now.

        Players play entirely from the /idle panel, so a player typing
        !sell or !harvest gets silence instead of a second, hidden way
        to play. The owner's admin commands (!sync, !snapshot, ...) keep
        working because they were always owner-gated.
        """
        if message.author.bot:
            return
        if await self.is_owner(message.author):
            await self.process_commands(message)

    async def setup_hook(self) -> None:
        """Start command publication without blocking the Discord gateway connection."""
        if self.command_sync_task is not None:
            raise RuntimeError("command sync task already scheduled")
        self.command_sync_task = asyncio.create_task(
            self._sync_commands_background(),
            name="idle-grow-command-sync",
        )


intents = discord.Intents.default()
intents.message_content = True
intents.members = True
# The presences intent is intentionally off: nothing reads member
# presence, and it is a privileged intent that costs gateway traffic.

bot = IdleGrowBot(command_prefix="!", intents=intents, help_command=None)


async def _configured_error_channel(guild_id: int | None):
    if guild_id is None or not hasattr(bot, "db"):
        return None
    try:
        resolved_guild_id = int(guild_id)
    except (TypeError, ValueError):
        logger.warning("Invalid guild ID supplied to error reporter: %r", guild_id)
        return None

    guild = bot.get_guild(resolved_guild_id)
    if guild is None:
        return None
    try:
        world = await bot.db.get_world(resolved_guild_id)
        channel_id = world.get(WORLD_SETTINGS_KEY, {}).get(ERROR_LOG_CHANNEL_KEY)
    except Exception:
        logger.exception("Failed to resolve error channel for guild %s", resolved_guild_id)
        return None
    if not channel_id:
        return None
    try:
        resolved_channel_id = int(channel_id)
    except (TypeError, ValueError):
        logger.warning(
            "Configured error channel ID is invalid for guild %s: %r",
            resolved_guild_id,
            channel_id,
        )
        return None
    channel = guild.get_channel(resolved_channel_id)
    return channel if isinstance(channel, discord.TextChannel) else None


async def _report_error(title: str, detail: str, *, guild_id: int | None) -> None:
    logger.error("%s | %s", title, detail)
    channel = await _configured_error_channel(guild_id)
    if channel is None:
        return
    guild = channel.guild
    member = guild.me
    if member is None:
        return
    permissions = channel.permissions_for(member)
    if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
        logger.warning("Configured error channel is unusable for guild %s", guild.id)
        return
    try:
        await channel.send(
            embed=discord.Embed(
                title=f"🚨 {title}",
                description=detail[:4000],
                color=discord.Color.red(),
            )
        )
    except discord.DiscordException:
        logger.exception("Failed to send command error to guild %s", guild.id)
    except Exception:
        logger.exception("Unexpected failure in guild error reporter for guild %s", guild.id)


async def _report_command_error(
    *,
    guild_id: int | None,
    title: str,
    description: str,
) -> None:
    await _report_error(title, description, guild_id=guild_id)


bot.report_command_error = _report_command_error


DISCORD_TROUBLE_MESSAGE = (
    "⚠️ Discord is having trouble right now — please try again in a moment."
)


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.CommandOnCooldown):
        return await ctx.send(f"⏳ Try again in **{error.retry_after:.1f}s**.")
    if isinstance(error, commands.MissingRequiredArgument):
        return await ctx.send(f"❌ Missing `{error.param.name}`. Try `/help` for usage.")
    if isinstance(error, commands.BadArgument):
        return await ctx.send("❌ I couldn't understand one of those values. Check the command usage and try again.")
    if isinstance(error, commands.CheckFailure):
        return await ctx.send("❌ You cannot use that command here.")

    original = getattr(error, "original", error)
    if isinstance(original, GuildContextRequired):
        return await ctx.send(f"❌ {original}.")
    if isinstance(original, discord.DiscordServerError):
        # Discord's own 5xx outage, not a bot fault: warn once, tell the
        # user, and keep it out of the guild error channel.
        logger.warning(
            "Discord server error during prefix command %s (guild=%s user=%s): %s",
            getattr(ctx.command, "qualified_name", "unknown"),
            getattr(ctx.guild, "id", None),
            getattr(ctx.author, "id", None),
            original,
        )
        try:
            await ctx.send(DISCORD_TROUBLE_MESSAGE)
        except discord.HTTPException:
            pass
        return

    guild_id = getattr(ctx.guild, "id", None)
    context = (
        f"command={getattr(ctx.command, 'qualified_name', 'unknown')} "
        f"guild={guild_id} channel={getattr(ctx.channel, 'id', None)} "
        f"user={getattr(ctx.author, 'id', None)} error={type(original).__name__}: {original}"
    )
    await _report_error("Prefix command failure", context, guild_id=guild_id)
    try:
        await ctx.send("❌ Something went wrong running that command. The error was recorded.")
    except discord.HTTPException:
        pass


async def _tree_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    original = getattr(error, "original", error)
    if isinstance(original, GuildContextRequired):
        message = f"❌ {original}."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass
        return
    if isinstance(original, discord.DiscordServerError):
        # Discord's own 5xx outage, not a bot fault: warn once, tell the
        # user, and keep it out of the guild error channel.
        logger.warning(
            "Discord server error during slash command %s (guild=%s user=%s): %s",
            getattr(interaction.command, "qualified_name", "unknown"),
            interaction.guild_id,
            interaction.user.id,
            original,
        )
        try:
            if interaction.response.is_done():
                await interaction.followup.send(DISCORD_TROUBLE_MESSAGE, ephemeral=True)
            else:
                await interaction.response.send_message(DISCORD_TROUBLE_MESSAGE, ephemeral=True)
        except discord.HTTPException:
            pass
        return

    detail = (
        f"command={getattr(interaction.command, 'qualified_name', 'unknown')} "
        f"guild={interaction.guild_id} channel={interaction.channel_id} user={interaction.user.id} "
        f"error={type(original).__name__}: {original}"
    )
    await _report_error("Slash command failure", detail, guild_id=interaction.guild_id)
    message = "❌ Something went wrong running that command. The error was recorded."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass


bot.tree.on_error = _tree_error


def database_backend_label(backend: object) -> str:
    """Display the verified runtime driver without exposing its connection URL."""
    if isinstance(backend, NeonScopedBackend):
        return "Neon PostgreSQL"
    return type(backend).__name__


@bot.event
async def on_ready():
    logger.info("=" * 40)
    logger.info("Idle Grow Op Enterprise Scoped is ONLINE")
    logger.info("Logged in as: %s", bot.user)
    logger.info("Bot ID: %s", bot.user.id if bot.user else "unknown")
    logger.info("Python: %s", platform.python_version())
    logger.info("Discord.py: %s", discord.__version__)
    logger.info(
        "Database: verified guild-scoped %s",
        database_backend_label(bot.db.backend),
    )
    logger.info("Loaded extensions: %s", ", ".join(sorted(bot.extensions)))
    logger.info(
        "Command sync: %s",
        (
            "success"
            if bot.command_sync_succeeded is True
            else "failed; gateway kept online"
            if bot.command_sync_succeeded is False
            else "still running"
        ),
    )
    logger.info("=" * 40)
    await bot.change_presence(activity=discord.Game(name="/idle • Growing 🌿"))


async def load_extensions() -> None:
    """Load every canonical Enterprise extension from the repository root."""
    failures = []
    for extension_name in GAME_EXTENSIONS:
        try:
            await bot.load_extension(extension_name)
            logger.info("Loaded extension: %s", extension_name)
        except Exception:
            logger.exception("Failed to load extension: %s", extension_name)
            failures.append(extension_name)
    if failures:
        raise RuntimeError(f"Required game extensions failed to load: {', '.join(failures)}")


def install_shutdown_signal_handlers(bot, loop=None) -> tuple[str, ...]:
    """Close the bot gracefully when the platform stops the process.

    A deploy sends SIGTERM; with no handler the process can die before
    main()'s finally block runs, and the final persistence flush in
    ScopedDatabaseManager.close() never happens — up to a flush interval
    of claims, bids and balances rolls back. Routing the signal into
    bot.close() unwinds bot.start() normally so the finally runs.
    """
    loop = loop or asyncio.get_running_loop()
    registered = []

    def _request_close(signame: str) -> None:
        logger.info("Received %s — closing the bot so pending writes flush", signame)
        loop.create_task(bot.close())

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_close, sig.name)
        except (NotImplementedError, RuntimeError):
            continue
        registered.append(sig.name)
    return tuple(registered)


async def main() -> None:
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing from the environment")

    database = await build_scoped_database()
    bot.db = database
    install_shutdown_signal_handlers(bot)
    try:
        async with bot:
            await load_extensions()
            await bot.start(TOKEN)
    finally:
        await database.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped by user")
    except Exception:
        logger.critical("Fatal startup failure\n%s", traceback.format_exc())
        raise
