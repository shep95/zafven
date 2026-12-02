"""`/search` — find messages across the server by keyword, person, or file.

Role-aware: it only looks in channels the person running the command can see and
read the history of, so private channels appear only for roles that already have
access to them. Discord gives bots no search API, so this walks recent history in
each readable channel (bounded per channel) and returns jump links.
"""
from __future__ import annotations

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("zafven.search")

_PER_CHANNEL = 400   # messages scanned per channel
_MAX_RESULTS = 15
_TIME_BUDGET = 60.0   # seconds; a huge server gets partial results instead of a hang


def _matches(msg: discord.Message, terms: list[str], author: discord.abc.User | None,
             files_only: bool, file_type: str) -> bool:
    if msg.author.bot:
        return False
    if author is not None and msg.author.id != author.id:
        return False
    if files_only or file_type:
        if not msg.attachments:
            return False
        if file_type and not any(a.filename.lower().endswith(file_type) for a in msg.attachments):
            return False
    if terms:
        hay = (msg.content or "").lower() + " " + " ".join(a.filename.lower() for a in msg.attachments)
        if not all(t in hay for t in terms):
            return False
    return True


class SearchCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="search", description="Find messages by keyword, person, or file in channels you can read.")
    @app_commands.describe(
        keywords="Words to look for (all must appear).",
        person="Only messages from this member.",
        files_only="Only messages with attachments.",
        file_type="Only attachments ending in this, e.g. .pdf or .png.",
        channel="Only search this channel.")
    @app_commands.guild_only()
    async def search(self, interaction: discord.Interaction, keywords: str = "",
                     person: discord.Member | None = None, files_only: bool = False,
                     file_type: str = "", channel: discord.TextChannel | None = None) -> None:
        terms = [t for t in keywords.lower().split() if t]
        file_type = file_type.strip().lower()
        if file_type and not file_type.startswith("."):
            file_type = "." + file_type
        if not terms and person is None and not files_only and not file_type:
            await interaction.response.send_message(
                "give me at least one filter: keywords, a person, or a file type.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)

        member = interaction.user
        guild = interaction.guild
        me = guild.me
        pool = [channel] if channel else list(guild.text_channels)
        readable = [
            ch for ch in pool
            if ch.permissions_for(member).view_channel and ch.permissions_for(member).read_message_history
            and ch.permissions_for(me).view_channel and ch.permissions_for(me).read_message_history
        ]
        if not readable:
            await interaction.followup.send("there are no channels here you (and i) can read.", ephemeral=True)
            return

        hits: list[discord.Message] = []
        scanned = 0
        deadline = time.monotonic() + _TIME_BUDGET
        timed_out = False
        for ch in readable:
            if len(hits) >= _MAX_RESULTS:
                break
            if time.monotonic() > deadline:
                timed_out = True      # big server: answer with what we have, don't hang
                break
            try:
                async for msg in ch.history(limit=_PER_CHANNEL):
                    scanned += 1
                    if _matches(msg, terms, person, files_only, file_type):
                        hits.append(msg)
                        if len(hits) >= _MAX_RESULTS:
                            break
            except discord.HTTPException:
                continue

        if not hits:
            await interaction.followup.send(
                f"nothing matched across {len(readable)} channel(s) ({scanned} recent messages checked)"
                + (" — i ran out of time before checking every channel; narrow it with `channel:`." if timed_out else "."),
                ephemeral=True)
            return

        hits.sort(key=lambda m: m.created_at, reverse=True)
        lines = []
        for m in hits:
            snippet = (m.content or "").replace("\n", " ")[:110] or "(no text)"
            files = f" 📎 {', '.join(a.filename for a in m.attachments[:2])}" if m.attachments else ""
            lines.append(f"[{m.created_at:%Y-%m-%d}] **{m.author.display_name}** in {m.channel.mention}: "
                         f"{snippet}{files} — [jump]({m.jump_url})")
        embed = discord.Embed(
            title=f"🔎 {len(hits)} result(s)",
            description="\n".join(lines)[:4000],
            color=discord.Color.blurple())
        embed.set_footer(text=f"searched {len(readable)} channel(s) you can read · last {_PER_CHANNEL} messages each"
                              + (" · stopped early (time limit) — narrow with channel:" if timed_out else ""))
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SearchCog(bot))
