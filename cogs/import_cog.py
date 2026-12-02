"""`/import` — mirror a social account into its own Discord channel (owner only).

`/import name link` creates a read-only `<name>-posts` channel under a "posts"
category, backfills the account's past posts (oldest first, throttled so Discord's
rate limits are respected), then keeps watching for new posts every few minutes,
24/7. Media shows inline via the original URLs. See core/social_import.py for which
platforms are supported and why some aren't.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from core import owner, social_import as si, store as store_mod
from core.resilience import guarded, spawn

log = logging.getLogger("zafven.import")

_NS = "imports"            # {name: {platform, handle, link, display, channel_id, seen: [...]}}
_SEEN_CAP = 3000
_POST_DELAY = 1.3          # seconds between mirrored posts (stays under Discord limits)
_PLATFORM_ICON = {"bluesky": "🦋", "mastodon": "🐘", "youtube": "▶️", "x": "𝕏", "rss": "📰"}


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (s or "account")[:80]


def _render(post: si.Post, display: str, platform: str) -> tuple[str | None, list[discord.Embed]]:
    icon = _PLATFORM_ICON.get(platform, "🔗")
    main = discord.Embed(description=(post.text or "")[:4000] or None, url=post.url or None,
                         timestamp=post.created, color=discord.Color.dark_gold())
    main.set_author(name=f"{icon} {display}", url=post.url or None)
    embeds = [main]
    if post.media:
        main.set_image(url=post.media[0])
        # embeds sharing the same url render as one gallery (up to 4 images)
        for extra in post.media[1:4]:
            e = discord.Embed(url=post.url or None)
            e.set_image(url=extra)
            embeds.append(e)
    content = post.video_url or (post.url if not post.media and platform == "youtube" else None)
    return content, embeds


class ImportCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._backfilling: set[tuple[int, str]] = set()
        self._watch.change_interval(minutes=max(2, config.IMPORT_POLL_MINUTES))
        self._watch.start()

    def cog_unload(self) -> None:
        self._watch.cancel()

    # ── storage ───────────────────────────────────────────────────────────
    async def _table(self, guild: discord.Guild):
        s = await store_mod.get_store(guild)
        return s, dict(s.get(_NS, {}) or {})

    async def _fetch(self, rec: dict, limit: int) -> list[si.Post]:
        src = si.Source(rec["platform"], rec["handle"], rec["link"], rec.get("display", ""))
        return await si.fetch(src, limit, youtube_key=config.YOUTUBE_API_KEY,
                              x_bearer=config.X_BEARER_TOKEN)

    async def _post_all(self, channel: discord.TextChannel, rec: dict, posts: list[si.Post],
                        guild: discord.Guild, name: str) -> int:
        """Post oldest-first, marking each as seen as it goes. Returns count posted."""
        n = 0
        for post in sorted(posts, key=lambda p: p.created.timestamp() if p.created else 0):
            content, embeds = _render(post, rec.get("display") or rec["handle"], rec["platform"])
            try:
                await channel.send(content=content, embeds=embeds,
                                   allowed_mentions=discord.AllowedMentions.none())
                n += 1
            except discord.HTTPException as exc:
                log.info("mirror post failed in %s: %s", channel.id, exc)
            s, table = await self._table(guild)
            cur = table.get(name)
            if cur is None:          # /unimport happened mid-run
                return n
            seen = cur.get("seen", [])
            seen.append(post.id)
            cur["seen"] = seen[-_SEEN_CAP:]
            table[name] = cur
            await s.set(_NS, table)
            await asyncio.sleep(_POST_DELAY)
        return n

    # ── commands ──────────────────────────────────────────────────────────
    @app_commands.command(name="import", description="Owner: mirror a social account's posts into a channel.")
    @app_commands.describe(name="Name for the posts channel (e.g. asher).",
                           link="Profile or feed link (Bluesky, Mastodon, YouTube, X, RSS).",
                           history="How many past posts to import (default 200).")
    @app_commands.guild_only()
    async def import_cmd(self, interaction: discord.Interaction, name: str, link: str,
                         history: int = 200) -> None:
        if not owner.is_owner(interaction.user.id):
            await interaction.response.send_message("owner only.", ephemeral=True)
            return
        try:
            src = si.detect(link)
        except si.ImportError_ as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        guild = interaction.guild
        if not guild.me.guild_permissions.manage_channels:
            await interaction.response.send_message("i need **Manage Channels** to create the posts channel.",
                                                    ephemeral=True)
            return
        history = max(1, min(history, config.IMPORT_MAX_HISTORY))
        await interaction.response.defer(ephemeral=True, thinking=True)

        # validate the source works before creating anything
        try:
            posts = await self._fetch({"platform": src.platform, "handle": src.handle,
                                       "link": src.link}, history)
        except si.ImportError_ as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("import fetch failed")
            await interaction.followup.send(f"❌ couldn't read that source: {exc}", ephemeral=True)
            return

        key = _slug(name)
        category = discord.utils.get(guild.categories, name="posts")
        try:
            if category is None:
                category = await guild.create_category("posts", reason="zafven /import")
            channel = discord.utils.get(guild.text_channels, name=f"{key}-posts")
            if channel is None:
                channel = await guild.create_text_channel(
                    f"{key}-posts", category=category,
                    overwrites={guild.default_role: discord.PermissionOverwrite(send_messages=False),
                                guild.me: discord.PermissionOverwrite(send_messages=True, embed_links=True)},
                    topic=f"mirrored from {src.link}", reason="zafven /import")
        except discord.HTTPException as exc:
            await interaction.followup.send(f"❌ couldn't create the channel: {exc}", ephemeral=True)
            return

        s, table = await self._table(guild)
        rec = {"platform": src.platform, "handle": src.handle, "link": src.link,
               "display": src.display or src.handle, "channel_id": channel.id,
               "seen": [], "created": int(time.time()),
               # the backfill survives restarts: the watcher resumes it until it's done
               "history": history, "backfill_done": False}
        table[key] = rec
        await s.set(_NS, table)

        await interaction.followup.send(
            f"📥 importing **{len(posts)}** past post(s) from {src.display or src.handle} into "
            f"{channel.mention}, oldest first. i'll keep it updated with new posts every "
            f"{config.IMPORT_POLL_MINUTES} min.", ephemeral=True)
        spawn(self._backfill(guild, key, channel, rec, posts), name=f"import-backfill-{key}")

    async def _backfill(self, guild, key, channel, rec, posts) -> None:
        self._backfilling.add((guild.id, key))
        try:
            n = await self._post_all(channel, rec, posts, guild, key)
            s, table = await self._table(guild)
            if key in table:
                table[key]["backfill_done"] = True
                await s.set(_NS, table)
            await channel.send(f"— imported {n} past post(s). new posts will appear here automatically. —")
        except Exception:  # noqa: BLE001
            log.exception("backfill failed")
        finally:
            self._backfilling.discard((guild.id, key))

    @app_commands.command(name="imports", description="Owner: list mirrored social accounts.")
    @app_commands.guild_only()
    async def imports_list(self, interaction: discord.Interaction) -> None:
        if not owner.is_owner(interaction.user.id):
            await interaction.response.send_message("owner only.", ephemeral=True)
            return
        _s, table = await self._table(interaction.guild)
        if not table:
            await interaction.response.send_message("nothing is being mirrored yet.", ephemeral=True)
            return
        lines = [f"• **{k}** — {v['platform']} `{v['handle']}` → <#{v['channel_id']}> "
                 f"({len(v.get('seen', []))} posted)" for k, v in table.items()]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="unimport", description="Owner: stop mirroring an account (keeps the channel).")
    @app_commands.guild_only()
    async def unimport(self, interaction: discord.Interaction, name: str) -> None:
        if not owner.is_owner(interaction.user.id):
            await interaction.response.send_message("owner only.", ephemeral=True)
            return
        s, table = await self._table(interaction.guild)
        if table.pop(_slug(name), None) is None:
            await interaction.response.send_message("no import by that name.", ephemeral=True)
            return
        await s.set(_NS, table)
        await interaction.response.send_message(f"stopped mirroring **{_slug(name)}**. the channel stays.",
                                                ephemeral=True)

    # ── 24/7 watcher ──────────────────────────────────────────────────────
    @tasks.loop(minutes=10)
    @guarded
    async def _watch(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                s, table = await self._table(guild)
            except Exception:  # noqa: BLE001
                continue
            for key, rec in table.items():
                if (guild.id, key) in self._backfilling:
                    continue
                try:
                    await self._check_one(guild, s, key, rec)
                except Exception as exc:  # noqa: BLE001 — one bad source mustn't stop the rest
                    log.info("mirror check failed for %s/%s: %s", guild.id, key, exc)

    async def _check_one(self, guild: discord.Guild, s, key: str, rec: dict) -> None:
        channel = guild.get_channel(rec.get("channel_id", 0))
        if not isinstance(channel, discord.TextChannel):
            # the channel was recreated (e.g. /clear everything) — find it by name again
            channel = discord.utils.get(guild.text_channels, name=f"{key}-posts")
            if channel is None:
                return
            _s, table = await self._table(guild)
            if key in table:
                table[key]["channel_id"] = channel.id
                await s.set(_NS, table)
        resuming = not rec.get("backfill_done", True)   # older records have no flag = done
        limit = int(rec.get("history", 20)) if resuming else 20
        latest = await self._fetch(rec, max(1, limit))
        seen = set(rec.get("seen", []))
        new = [p for p in latest if p.id not in seen]
        if resuming:
            # a restart interrupted the first import — finish it, oldest first
            self._backfilling.add((guild.id, key))
            try:
                await self._post_all(channel, rec, new, guild, key)
                _s, table = await self._table(guild)
                if key in table:
                    table[key]["backfill_done"] = True
                    await s.set(_NS, table)
            finally:
                self._backfilling.discard((guild.id, key))
        elif new:
            await self._post_all(channel, rec, new, guild, key)

    @_watch.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ImportCog(bot))
