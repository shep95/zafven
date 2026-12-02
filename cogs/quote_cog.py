"""`/quote` + 'Quote this message' — turn a message into a shareable quote image.

Ways in:
  • right-click (or long-press) any message → Apps → **Quote this message** — reads
    that message + its author's avatar.
  • `/quote message_link:` — quote a message from this server by link.
  • `/quote text:` — quote yourself (your name + avatar).
  • `/quote image:` with no text — zafven writes one short original line inspired
    by the picture (labelled ai-generated; never attributed to anyone pictured).
  • `/quote theme:` picks the wallpaper by name — golden hour, amber haze, emerald
    veil — or "surprise me" for a random one (the default).

Cards are set on a random Asherin Empire background (amber / emerald / gold), with
placement, ink and spacing computed per image (see core/quoteimg.py). Rendered
locally with Pillow. Linked messages are only quoted when the caller can read
that channel, so /quote can't leak messages from channels they can't see.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from core import quote_press, quoteimg
from core.brain_loader import load
from core.model_gateway import GatewayError
from core.quote_images import MAX_IMAGE_BYTES, MAX_QUOTE_CHARS, QuoteImageError, vision_image

log = logging.getLogger("zafven.quote")

MESSAGE_LINK = re.compile(
    r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?$")
_AI_FOOTER = "image-inspired · ai-generated"


async def _avatar_bytes(user: discord.abc.User) -> bytes | None:
    try:
        asset = user.display_avatar.replace(size=512, static_format="png")
        return await asset.read()
    except (discord.HTTPException, discord.NotFound):
        return None


def _handle(user: discord.abc.User) -> str:
    uname = getattr(user, "name", "") or ""
    return f"@{uname}" if uname else ""


def _check_length(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise QuoteImageError("there's no text in that message to quote (it's an image/embed/sticker only).")
    if len(text) > MAX_QUOTE_CHARS:
        raise QuoteImageError(
            f"that's too long for a quote card — keep it under {MAX_QUOTE_CHARS} characters. "
            "i won't silently cut someone's words.")
    return text


THEME_CHOICES = [app_commands.Choice(name="surprise me (random)", value="random")] + [
    app_commands.Choice(name=t.title, value=key) for key, t in quoteimg.THEMES.items()]


async def _render(author: discord.abc.User, text: str, seed: int, footer: str = "",
                  theme: str | None = None) -> bytes:
    avatar = await _avatar_bytes(author)
    # a named theme if chosen, else a random Asherin background seeded per quote
    background = theme if theme in quoteimg.THEMES else None
    # rendered on the quote press: worker processes + a bounded queue, so a crowd of
    # /quote requests runs in parallel and never freezes the bot (core/quote_press.py)
    return await quote_press.press().render(
        avatar, text, author.display_name, _handle(author), footer, background, seed)


class QuoteCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._menu = app_commands.ContextMenu(name="Quote this message", callback=self._quote_message)
        self.bot.tree.add_command(self._menu)

    def cog_unload(self) -> None:
        self.bot.tree.remove_command(self._menu.name, type=self._menu.type)
        quote_press.reset()

    # ── access checks ────────────────────────────────────────────────────
    async def source_message(self, interaction: discord.Interaction, link: str) -> discord.Message:
        match = MESSAGE_LINK.fullmatch(link.strip())
        if match is None or interaction.guild is None or int(match[1]) != interaction.guild.id:
            raise QuoteImageError(
                "use a message link from this server (right-click a message → **Copy Message Link**).")
        channel = interaction.guild.get_channel_or_thread(int(match[2]))
        if channel is None:
            raise QuoteImageError("i can't find that message's channel.")
        user_perms = channel.permissions_for(interaction.user)
        if not (user_perms.view_channel and user_perms.read_message_history):
            raise QuoteImageError("you need access to that channel (and Read Message History) to quote from it.")
        mine = channel.permissions_for(interaction.guild.me)
        if not (mine.view_channel and mine.read_message_history):
            raise QuoteImageError("i need access and Read Message History in that channel.")
        try:
            return await channel.fetch_message(int(match[3]))
        except discord.HTTPException as exc:
            raise QuoteImageError("i couldn't fetch that message (it may be deleted).") from exc

    async def _inspired_text(self, image: discord.Attachment) -> str:
        if not (image.content_type or "").startswith("image/") or image.size > MAX_IMAGE_BYTES:
            raise QuoteImageError("attach an image no larger than 8 MB.")
        normalized = await asyncio.to_thread(vision_image, await image.read())
        text = await self.bot.gateway.narrate(
            load("persona"),
            "write one short, original quote inspired by the visible image (at most 35 words). "
            "return only the quote. do not claim anyone pictured said it, identify people, "
            "or invent a source or factual backstory.",
            image_bytes=normalized, image_mime="image/jpeg", web_search=False, max_tokens=120)
        return text.strip().strip('"“”')

    # ── context menu: right-click a message → Apps → Quote this message ──────
    async def _quote_message(self, interaction: discord.Interaction, message: discord.Message) -> None:
        await interaction.response.defer(thinking=True)
        try:
            if interaction.guild is None or message.guild is None or interaction.guild.id != message.guild.id:
                raise QuoteImageError("quote a message in this server.")
            text = _check_length(message.clean_content or message.content)
            png = await _render(message.author, text, message.id)
            await interaction.followup.send(file=discord.File(io.BytesIO(png), filename="quote.png"),
                                            allowed_mentions=discord.AllowedMentions.none())
        except QuoteImageError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send("❌ i couldn't make that quote right now — try again.", ephemeral=True)

    # ── slash: /quote ─────────────────────────────────────────────────────
    @app_commands.command(name="quote", description="Make a quote image from a message link, your own words, or an image.")
    @app_commands.describe(
        message_link="Link to a message in this server (right-click a message → Copy Message Link).",
        text="Or type the words to quote (uses YOUR name + avatar).",
        image="With no text: zafven writes a short original quote inspired by this image.",
        theme="Wallpaper: golden hour, amber haze, emerald veil — or surprise me.")
    @app_commands.choices(theme=THEME_CHOICES)
    @app_commands.guild_only()
    async def quote(self, interaction: discord.Interaction, message_link: str | None = None,
                    text: str | None = None, image: discord.Attachment | None = None,
                    theme: app_commands.Choice[str] | None = None) -> None:
        await interaction.response.defer(thinking=True)
        bg = theme.value if theme is not None else None
        try:
            if message_link:
                if text:
                    raise QuoteImageError("use a message link for its own words, or text for your own — not both.")
                source = await self.source_message(interaction, message_link)
                png = await _render(source.author, _check_length(source.clean_content or source.content), source.id,
                                    theme=bg)
            elif text and text.strip():
                png = await _render(interaction.user, _check_length(text), interaction.id, theme=bg)
            elif image is not None:
                line = _check_length(await self._inspired_text(image))
                png = await _render(interaction.user, line, interaction.id, footer=_AI_FOOTER, theme=bg)
            else:
                await interaction.followup.send(
                    "give me something to quote: a **message link**, **text** for your own quote, or an "
                    "**image** to inspire one. tip: right-click any message → **Apps → Quote this message**.",
                    ephemeral=True)
                return
            await interaction.followup.send(file=discord.File(io.BytesIO(png), filename="quote.png"),
                                            allowed_mentions=discord.AllowedMentions.none())
        except QuoteImageError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
        except (discord.HTTPException, GatewayError) as exc:
            log.info("quote creation unavailable: %s", exc)
            await interaction.followup.send("❌ i couldn't make that quote right now — try again.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(QuoteCog(bot))
