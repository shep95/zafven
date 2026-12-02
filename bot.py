"""zafven - a Discord companion, music, Bible, and server-management bot.

Mistral powers chat, vision, summaries, and knowledge workflows through a single
ModelGateway (spoken TTS waits on a dedicated provider). Server features such as music, Bible reference replies, join/leave
logging and manual inactive cleanup work independently of the model.
Automatic content policing is not installed.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import AsyncExitStack

import discord
from discord.ext import commands

import config
from core.model_gateway import ModelGateway
from core.intelligence import Intelligence
from core.command_sync import CommandSync
from core.voice_pool import VoicePool
from core.voice_workers import VoiceWorker

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("zafven")

INITIAL_COGS = [
    "cogs.vibe_cog",
    "cogs.imagine_cog",
    "cogs.quote_cog",
    "cogs.audit_cog",
    "cogs.tools_cog",
    "cogs.synthesize_cog",
    "cogs.council_cog",
    "cogs.forge_cog",
    "cogs.knowledge_cog",
    "cogs.media_cog",
    "cogs.ranks_cog",
    "cogs.capsule_cog",
    "cogs.mood_cog",
    "cogs.cipher_cog",
    "cogs.bible_cog",
    "cogs.chat_cog",
    "cogs.voice_cog",
    "cogs.voice_pool_cog",
    "cogs.music_cog",
    "cogs.culture_cog",
    "cogs.brain_cog",
    "cogs.asher_patterns_cog",
    "cogs.teach_cog",
    "cogs.persona_cog",
    "cogs.logging_cog",
    "cogs.messagelog_cog",
    "cogs.backup_cog",
    "cogs.user_memory_cog",
    "cogs.public_bot_cog",
    "cogs.reinvite_cog",
    "cogs.moderation_cog",
    "cogs.intel_cog",
    "cogs.report_cog",
    "cogs.invites_cog",
    "cogs.safety_cog",
    "cogs.listen_cog",
    "cogs.owner_cog",
    "cogs.search_cog",
    "cogs.sports_cog",
    "cogs.import_cog",
    "cogs.intelligence_cog",
    "cogs.help_cog",
]


def _load_opus() -> None:
    """Explicitly load libopus (needed to encode voice audio for playback/TTS).

    discord.py's auto-loader uses find_library, which fails in minimal containers
    even when libopus is installed — so load it directly by filename.
    """
    if discord.opus.is_loaded():
        return
    candidates = [
        "libopus.so.0", "libopus.so", "opus",
        "/usr/lib/x86_64-linux-gnu/libopus.so.0",
        "/usr/lib/aarch64-linux-gnu/libopus.so.0",
    ]
    for name in candidates:
        try:
            discord.opus.load_opus(name)
            log.info("Loaded libopus via %s", name)
            return
        except Exception:  # noqa: BLE001
            continue
    log.warning("Could not load libopus — voice playback (/say, /play, TTS) may not work.")


SAFE_MENTIONS = discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True)


def build_intents() -> discord.Intents:
    intents = discord.Intents.default()
    intents.members = True
    intents.message_content = True
    return intents


class Zafven(commands.Bot):
    def __init__(self) -> None:
        # Safe by default: nothing the bot posts (AI replies, mirrored posts, quoted
        # text) can ping @everyone/@here or a role. Features that must ping mods pass
        # their own allowed_mentions, which overrides this for that message only.
        super().__init__(command_prefix="!", intents=build_intents(), help_command=None,
                         allowed_mentions=SAFE_MENTIONS)
        self.gateway = ModelGateway()
        # The Asherin adaptive-intelligence layer (scoped memory + pattern
        # intelligence + learning) sits above the gateway. Fail-open: if disabled or
        # broken, chat still works — cogs guard on `getattr(bot, "intelligence", None)`.
        self.intelligence = Intelligence(self.gateway) if config.INTELLIGENCE_ENABLED else None
        self.voice_pool = VoicePool(self)
        self.command_sync = CommandSync(self, config.GUILD_ID)

    async def setup_hook(self) -> None:
        _load_opus()
        await self.gateway.start()
        self.tree.on_error = self.on_app_command_error
        for ext in INITIAL_COGS:
            try:
                await self.load_extension(ext)
                log.info("Loaded %s", ext)
            except Exception:  # noqa: BLE001
                log.exception("Failed to load %s; command publication aborted", ext)
                raise

        await self.command_sync.publish()

    async def on_ready(self) -> None:
        log.info("zafven online as %s (id=%s)", self.user, self.user.id if self.user else "?")
        await self.change_presence(activity=discord.Game(name="/commands • reading the patterns"))
        await self.command_sync.guilds()
        # Bind the global (cross-guild) pattern registry to a host guild store once
        # the bot knows what guilds it's in. Safe if global learning is disabled.
        if self.intelligence is not None and config.GLOBAL_LEARNING_ENABLED:
            try:
                await self.intelligence.ensure_global(self)
            except Exception:  # noqa: BLE001
                log.exception("global learning bind failed")

    async def on_guild_join(self, guild):
        try:
            await self.command_sync.guild(guild, force=True)
        except discord.DiscordException as error:
            log.warning("Command refresh failed for newly joined guild %s (%s)", guild.id, type(error).__name__)

    async def on_app_command_error(self, interaction: discord.Interaction,
                                   error: discord.app_commands.AppCommandError) -> None:
        if isinstance(error, (discord.app_commands.CommandNotFound, discord.app_commands.CommandSignatureMismatch)):
            await self._respond(interaction, "That command has changed or been retired. Use /commands for the current list, then reopen Discord's command menu.")
            return
        if isinstance(error, discord.app_commands.NoPrivateMessage):
            await self._respond(interaction, "Use that command in a server.")
            return
        if isinstance(error, discord.app_commands.MissingPermissions):
            await self._respond(interaction, "You don't have permission to use this command.")
            return
        if isinstance(error, discord.app_commands.BotMissingPermissions):
            await self._respond(interaction, "I'm missing a permission I need for that: "
                                + ", ".join(error.missing_permissions) + ".")
            return
        if isinstance(error, discord.app_commands.CommandOnCooldown):
            await self._respond(interaction, f"Slow down — try again in {error.retry_after:.0f}s.")
            return
        if isinstance(error, discord.app_commands.CheckFailure):
            await self._respond(interaction, "You can't use that command here.")
            return
        log.exception("Unhandled app-command error", exc_info=error)
        # Don't echo internals (paths, keys, payloads) into chat — the log has them.
        cause = getattr(error, "original", error)
        await self._respond(interaction, f"Something went wrong on my side ({type(cause).__name__}). "
                                         "It's been logged — try again in a moment.")

    @staticmethod
    async def _respond(interaction: discord.Interaction, content: str) -> None:
        try:
            if interaction.response.is_done():
                await interaction.followup.send(content, ephemeral=True)
            else:
                await interaction.response.send_message(content, ephemeral=True)
        except discord.HTTPException:
            pass

    async def close(self) -> None:
        # let cogs save in-flight work (e.g. quotes mid-render) before going down
        for cog in list(self.cogs.values()):
            hook = getattr(cog, "on_shutdown", None)
            if hook is not None:
                try:
                    await asyncio.wait_for(hook(), timeout=8)
                except Exception:  # noqa: BLE001 — shutdown must always finish
                    log.exception("shutdown hook failed in %s", type(cog).__name__)
        await self.gateway.close()
        await super().close()


async def main() -> None:
    problems = config.validate()
    if problems:
        raise SystemExit("Configuration errors:\n  - " + "\n  - ".join(problems)
                         + "\nCopy .env.example to .env (or set Railway Variables) and fill them in.")
    for note in config.warnings():
        log.warning(note)
    async with AsyncExitStack() as stack:
        bot = await stack.enter_async_context(Zafven())
        # Railway stops a deploy with SIGTERM: close cleanly instead of being killed
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, lambda: asyncio.ensure_future(bot.close()))
            except (NotImplementedError, RuntimeError):
                pass
        primary_task = asyncio.create_task(bot.start(config.TOKEN))
        ready_task = asyncio.create_task(bot.wait_until_ready())
        tasks = [primary_task, ready_task]
        try:
            done, _ = await asyncio.wait((primary_task, ready_task), return_when=asyncio.FIRST_COMPLETED)
            if primary_task in done:
                await primary_task
                return
            await ready_task
            for index, token in enumerate(config.VOICE_BOT_TOKENS, 1):
                worker = await stack.enter_async_context(VoiceWorker(bot.gateway))
                bot.voice_pool.add(worker)
                task = asyncio.create_task(worker.start(token))
                tasks.append(task)
                task.add_done_callback(lambda task, index=index: _worker_finished(task, index))
            await primary_task
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def _worker_finished(task, index):
    if not task.cancelled() and task.exception() is not None:
        # Log only the class, never token-bearing configuration or request data.
        log.error("Voice helper %s stopped (%s); other accounts remain available.",
                  index, type(task.exception()).__name__)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Shutting down.")
