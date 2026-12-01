"""zafven - a Discord companion, music, Bible, and server-management bot.

Gemini powers chat, TTS, summaries, and knowledge workflows through a single
ModelGateway. Server features such as music, Bible reference replies, join/leave
logging, inactive cleanup, and profanity filtering avoid the removed occult
reading command surface.
"""
from __future__ import annotations

import asyncio
import logging

import discord
from discord.ext import commands

import config
from core.model_gateway import ModelGateway
from core.intelligence import Intelligence

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("zafven")

INITIAL_COGS = [
    "cogs.vibe_cog",
    "cogs.imagine_cog",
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
    "cogs.music_cog",
    "cogs.culture_cog",
    "cogs.brain_cog",
    "cogs.teach_cog",
    "cogs.persona_cog",
    "cogs.logging_cog",
    "cogs.messagelog_cog",
    "cogs.moderation_cog",
    "cogs.profanity_cog",
    "cogs.antispam_cog",
    "cogs.antiharass_cog",
    "cogs.antimanip_cog",
    "cogs.intel_cog",
    "cogs.seven_sins_cog",
    "cogs.filescan_cog",
    "cogs.report_cog",
    "cogs.invites_cog",
    "cogs.safety_cog",
    "cogs.listen_cog",
    "cogs.owner_cog",
    "cogs.search_cog",
    "cogs.sports_cog",
    "cogs.import_cog",
    "cogs.quote_cog",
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


def build_intents() -> discord.Intents:
    intents = discord.Intents.default()
    intents.members = True
    intents.message_content = True
    return intents


class Zafven(commands.Bot):
    def __init__(self) -> None:
        super().__init__(command_prefix="!", intents=build_intents(), help_command=None)
        self.gateway = ModelGateway()
        # The Asherin adaptive-intelligence layer (scoped memory + pattern
        # intelligence + learning) sits above the gateway. Fail-open: if disabled or
        # broken, chat still works — cogs guard on `getattr(bot, "intelligence", None)`.
        self.intelligence = Intelligence(self.gateway) if config.INTELLIGENCE_ENABLED else None

    async def setup_hook(self) -> None:
        _load_opus()
        await self.gateway.start()
        self.tree.on_error = self.on_app_command_error
        for ext in INITIAL_COGS:
            try:
                await self.load_extension(ext)
                log.info("Loaded %s", ext)
            except Exception:  # noqa: BLE001
                log.exception("Failed to load %s", ext)

        if config.GUILD_ID:
            guild = discord.Object(id=config.GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("Synced %d commands to guild %s", len(synced), config.GUILD_ID)
        else:
            synced = await self.tree.sync()
            log.info("Synced %d commands globally (may take up to 1h)", len(synced))

    async def on_ready(self) -> None:
        log.info("zafven online as %s (id=%s)", self.user, self.user.id if self.user else "?")
        await self.change_presence(activity=discord.Game(name="/help • reading the patterns"))
        # Bind the global (cross-guild) pattern registry to a host guild store once
        # the bot knows what guilds it's in. Safe if global learning is disabled.
        if self.intelligence is not None and config.GLOBAL_LEARNING_ENABLED:
            try:
                await self.intelligence.ensure_global(self)
            except Exception:  # noqa: BLE001
                log.exception("global learning bind failed")

    async def on_app_command_error(self, interaction: discord.Interaction,
                                   error: discord.app_commands.AppCommandError) -> None:
        if isinstance(error, discord.app_commands.MissingPermissions):
            await self._respond(interaction, "You don't have permission to use this command.")
            return
        log.exception("Unhandled app-command error", exc_info=error)
        await self._respond(interaction, f"Something went wrong: `{error}`")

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
        await self.gateway.close()
        await super().close()


async def main() -> None:
    problems = config.validate()
    if problems:
        raise SystemExit("Configuration errors:\n  - " + "\n  - ".join(problems)
                         + "\nCopy .env.example to .env (or set Railway Variables) and fill them in.")
    async with Zafven() as bot:
        await bot.start(config.TOKEN)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Shutting down.")
