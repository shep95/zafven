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
  • `/rerunquote` — redraws YOUR quotes that failed for a reason that wasn't yours
    (the press was busy, a render timed out, the AI line or Discord errored, or the
    bot restarted mid-render). Each request is kept as a small "quote job", so a
    rerun draws exactly the card that was asked for. Kept per person per server:
    the last 10, for 7 days. Mistakes (too long, no access) aren't saved — fix and
    run /quote again.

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
import time

import aiohttp

import discord
from discord import app_commands
from discord.ext import commands

from core import quote_press, quoteimg, store as store_mod
from core.quote_press import QuoteBusyError
from core.brain_loader import load
from core.model_gateway import GatewayError
from core.quote_images import MAX_IMAGE_BYTES, MAX_QUOTE_CHARS, QuoteImageError, vision_image

log = logging.getLogger("zafven.quote")

MESSAGE_LINK = re.compile(
    r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?$")
_AI_FOOTER = "image-inspired · ai-generated"

_NS_FAILED = "quote_failed"          # {user_id: [job, ...]} in each server's store
_MAX_PER_USER = 10
_MAX_INFLIGHT_PER_USER = 3
_KEEP_SECONDS = 7 * 24 * 3600
_SAVE_DELAY = 3.0                    # batch store writes (a failure burst = one write)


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


class _RetryableError(Exception):
    """A failure that isn't the user's fault — the job is saved for /rerunquote."""


class QuoteCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._menu = app_commands.ContextMenu(name="Quote this message", callback=self._quote_message)
        self.bot.tree.add_command(self._menu)
        self._inflight: dict[str, tuple[int, dict]] = {}     # job id -> (guild id, job)
        self._failed: dict[int, dict[str, list[dict]]] = {}  # guild id -> {user id: jobs}
        self._save_tasks: dict[int, asyncio.Task] = {}

    def cog_unload(self) -> None:
        self.bot.tree.remove_command(self._menu.name, type=self._menu.type)
        quote_press.reset()

    # ── access checks ────────────────────────────────────────────────────
    async def source_message(self, interaction: discord.Interaction, link: str) -> discord.Message:
        match = MESSAGE_LINK.fullmatch(link.strip())
        if match is None or interaction.guild is None or int(match[1]) != interaction.guild.id:
            raise QuoteImageError(
                "use a message link from this server (right-click a message → **Copy Message Link**).")
        return await self._fetch_source(interaction.guild, interaction.user, int(match[2]), int(match[3]))

    async def _fetch_source(self, guild: discord.Guild, user, channel_id: int, message_id: int) -> discord.Message:
        channel = guild.get_channel_or_thread(channel_id)
        if channel is None:
            raise QuoteImageError("i can't find that message's channel.")
        user_perms = channel.permissions_for(user)
        if not (user_perms.view_channel and user_perms.read_message_history):
            raise QuoteImageError("you need access to that channel (and Read Message History) to quote from it.")
        mine = channel.permissions_for(guild.me)
        if not (mine.view_channel and mine.read_message_history):
            raise QuoteImageError("i need access and Read Message History in that channel.")
        try:
            return await channel.fetch_message(message_id)
        except discord.NotFound as exc:
            raise QuoteImageError("i couldn't fetch that message (it may be deleted).") from exc
        except discord.HTTPException as exc:
            raise _RetryableError(f"discord error fetching the message ({exc.status})") from exc

    async def _inspired_text(self, image_bytes: bytes) -> str:
        normalized = await asyncio.to_thread(vision_image, image_bytes)
        text = await self.bot.gateway.narrate(
            load("persona"),
            "write one short, original quote inspired by the visible image (at most 35 words). "
            "return only the quote. do not claim anyone pictured said it, identify people, "
            "or invent a source or factual backstory.",
            image_bytes=normalized, image_mime="image/jpeg", web_search=False, max_tokens=120)
        return text.strip().strip('"“”')

    # ── quote jobs: one recipe for /quote, the context menu and /rerunquote ──
    async def _draw(self, guild: discord.Guild, user, job: dict, image: discord.Attachment | None = None,
                    source: discord.Message | None = None) -> bytes:
        """Render a job. User mistakes raise QuoteImageError; anything retryable raises
        _RetryableError (the caller saves the job for /rerunquote)."""
        try:
            seed = int(job["id"])
            if job["kind"] == "message":
                if source is None:       # reruns / links fetch fresh, with permission checks
                    source = await self._fetch_source(guild, user, job["src"][0], job["src"][1])
                return await _render(source.author, _check_length(source.clean_content or source.content),
                                     source.id, theme=job.get("theme"))
            if job["kind"] == "text":
                return await _render(user, _check_length(job["text"]), seed, theme=job.get("theme"))
            # image-inspired: keep the AI's line once written, so a rerun reuses it
            if not job.get("text"):
                data = await self._image_bytes(job, image)
                job["text"] = _check_length(await self._inspired_text(data))
            return await _render(user, _check_length(job["text"]), seed, footer=_AI_FOOTER,
                                 theme=job.get("theme"))
        except QuoteBusyError as exc:
            raise _RetryableError(str(exc)) from exc
        except QuoteImageError:
            raise
        except _RetryableError:
            raise
        except GatewayError as exc:
            raise _RetryableError(f"the AI line couldn't be written ({exc})") from exc
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise _RetryableError(f"network hiccup ({type(exc).__name__})") from exc
        except Exception as exc:  # noqa: BLE001 — never leave a quote at "thinking"
            log.exception("quote render crashed")
            raise _RetryableError(f"the renderer crashed ({type(exc).__name__})") from exc

    @staticmethod
    async def _image_bytes(job: dict, image: discord.Attachment | None) -> bytes:
        if image is not None:
            if not (image.content_type or "").startswith("image/") or image.size > MAX_IMAGE_BYTES:
                raise QuoteImageError("attach an image no larger than 8 MB.")
            return await image.read()
        url = job.get("image_url")
        if not url:
            raise QuoteImageError("the original image is gone — run /quote with it again.")
        async with aiohttp.ClientSession(trust_env=True) as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status in (403, 404):
                    raise QuoteImageError("the original image link expired — run /quote with it again.")
                resp.raise_for_status()
                data = await resp.read()
        if len(data) > MAX_IMAGE_BYTES:
            raise QuoteImageError("attach an image no larger than 8 MB.")
        return data

    async def _run_job(self, interaction: discord.Interaction, job: dict,
                       image: discord.Attachment | None = None,
                       source: discord.Message | None = None) -> None:
        """Draw and post one job; on a retryable failure, save it for /rerunquote."""
        guild = interaction.guild
        # fairness under load: one person can't fill the press queue by themselves
        mine = sum(1 for _g, j in self._inflight.values() if j.get("user") == job["user"])
        if mine >= _MAX_INFLIGHT_PER_USER:
            await interaction.followup.send(
                f"❌ you already have {mine} quotes being drawn — wait for those to finish first.",
                ephemeral=True)
            return
        self._inflight[job["id"]] = (guild.id, job)
        try:
            png = await self._draw(guild, interaction.user, job, image, source)
        except QuoteImageError as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except _RetryableError as exc:
            await self._record_failure(guild, job, str(exc))
            await interaction.followup.send(
                f"❌ {exc}\n💾 saved — run `/rerunquote` to redraw it when you're ready.", ephemeral=True)
            return
        finally:
            self._inflight.pop(job["id"], None)
        try:
            await interaction.followup.send(file=discord.File(io.BytesIO(png), filename="quote.png"),
                                            allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            # drawn but couldn't be delivered (the 15-minute reply window ran out in a
            # long queue, or Discord hiccuped) — keep it for /rerunquote
            log.info("quote drawn but not delivered: %s", exc)
            await self._record_failure(guild, job, "it was drawn but discord didn't accept the reply")

    # ── failed-job storage (per server, per user) ─────────────────────────
    async def _jobs(self, guild: discord.Guild) -> dict[str, list[dict]]:
        if guild.id not in self._failed:
            try:
                s = await store_mod.get_store(guild)
                data = s.get(_NS_FAILED, {}) or {}
            except Exception:  # noqa: BLE001 — storage is best-effort
                data = {}
            self._failed[guild.id] = {k: list(v) for k, v in data.items() if isinstance(v, list)}
        return self._failed[guild.id]

    async def _record_failure(self, guild: discord.Guild, job: dict, reason: str) -> None:
        jobs = await self._jobs(guild)
        mine = [j for j in jobs.get(str(job["user"]), []) if j.get("id") != job["id"]]
        saved = {**job, "reason": reason[:200], "ts": int(time.time())}
        mine = (mine + [saved])[-_MAX_PER_USER:]
        jobs[str(job["user"])] = mine
        self._schedule_save(guild)

    def _schedule_save(self, guild: discord.Guild) -> None:
        task = self._save_tasks.get(guild.id)
        if task is not None and not task.done():
            return                                   # a write is already queued

        async def later():
            await asyncio.sleep(_SAVE_DELAY)
            await self._save(guild)
        self._save_tasks[guild.id] = asyncio.create_task(later())

    async def _save(self, guild: discord.Guild) -> None:
        now = time.time()
        jobs = self._failed.get(guild.id, {})
        clean = {uid: [j for j in js if now - j.get("ts", now) < _KEEP_SECONDS]
                 for uid, js in jobs.items()}
        clean = {uid: js for uid, js in clean.items() if js}
        self._failed[guild.id] = clean
        try:
            s = await store_mod.get_store(guild)
            await s.set(_NS_FAILED, clean)
        except Exception:  # noqa: BLE001
            log.exception("could not save failed quotes")

    async def on_shutdown(self) -> None:
        """Bot is stopping (deploy/restart): quotes still being drawn are saved as
        failed so /rerunquote can finish them after the restart."""
        for _jid, (guild_id, job) in list(self._inflight.items()):
            guild = self.bot.get_guild(guild_id)
            if guild is not None:
                await self._record_failure(guild, job, "the bot restarted while drawing it")
        for guild_id in {g for g, _j in self._inflight.values()} | set(self._save_tasks):
            task = self._save_tasks.get(guild_id)
            if task is not None and not task.done():
                task.cancel()
            guild = self.bot.get_guild(guild_id)
            if guild is not None:
                await self._save(guild)
        self._inflight.clear()

    # ── context menu: right-click a message → Apps → Quote this message ──────
    async def _quote_message(self, interaction: discord.Interaction, message: discord.Message) -> None:
        await interaction.response.defer(thinking=True)
        if interaction.guild is None or message.guild is None or interaction.guild.id != message.guild.id:
            await interaction.followup.send("❌ quote a message in this server.", ephemeral=True)
            return
        job = {"id": str(interaction.id), "user": interaction.user.id, "kind": "message",
               "src": [message.channel.id, message.id], "theme": None}
        await self._run_job(interaction, job, source=message)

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
        job: dict = {"id": str(interaction.id), "user": interaction.user.id,
                     "theme": theme.value if theme is not None else None}
        if message_link:
            if text:
                await interaction.followup.send(
                    "❌ use a message link for its own words, or text for your own — not both.", ephemeral=True)
                return
            match = MESSAGE_LINK.fullmatch(message_link.strip())
            if match is None or int(match[1]) != interaction.guild.id:
                await interaction.followup.send(
                    "❌ use a message link from this server (right-click a message → **Copy Message Link**).",
                    ephemeral=True)
                return
            job.update(kind="message", src=[int(match[2]), int(match[3])])
        elif text and text.strip():
            job.update(kind="text", text=text.strip())
        elif image is not None:
            job.update(kind="inspired", image_url=image.url)
        else:
            await interaction.followup.send(
                "give me something to quote: a **message link**, **text** for your own quote, or an "
                "**image** to inspire one. tip: right-click any message → **Apps → Quote this message**.",
                ephemeral=True)
            return
        await self._run_job(interaction, job, image)

    # ── slash: /rerunquote ────────────────────────────────────────────────
    @app_commands.command(name="rerunquote", description="Redraw your quotes that failed (busy, timeout, or a restart).")
    @app_commands.guild_only()
    async def rerunquote(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        jobs = await self._jobs(interaction.guild)
        key = str(interaction.user.id)
        now = time.time()
        mine = [j for j in jobs.get(key, []) if now - j.get("ts", now) < _KEEP_SECONDS]
        if not mine:
            await interaction.followup.send("you don't have any failed quotes to rerun — you're all caught up. ✨",
                                            ephemeral=True)
            return
        done, still, dropped = 0, [], []
        for job in mine:
            try:
                png = await self._draw(interaction.guild, interaction.user, job)
            except QuoteImageError as exc:            # can't ever work now (deleted, expired…)
                dropped.append(str(exc))
                continue
            except _RetryableError as exc:
                still.append({**job, "reason": str(exc)[:200], "ts": job.get("ts", int(now))})
                continue
            await interaction.followup.send(file=discord.File(io.BytesIO(png), filename="quote.png"),
                                            allowed_mentions=discord.AllowedMentions.none())
            done += 1
        if still:
            jobs[key] = still
        else:
            jobs.pop(key, None)
        self._schedule_save(interaction.guild)
        summary = [f"🔁 rerun done — **{done}** redrawn"]
        if still:
            summary.append(f"**{len(still)}** still failing ({still[0]['reason']}) — try `/rerunquote` again soon")
        if dropped:
            summary.append(f"**{len(dropped)}** can't be redrawn ({dropped[0]}) and were cleared")
        await interaction.followup.send(". ".join(summary) + ".", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(QuoteCog(bot))
