"""Daily sports-betting pick, posted to the server's betting channel.

Once a day (SPORTS_PICK_HOUR_UTC) the bot pulls moneyline odds, runs the consensus
de-vig + line-shopping model (core/sportspick.py), and posts ONE pick — the highest
expected-value outcome — to the betting channel in every server it's in. Each server
gets at most one automatic pick per day, even across restarts. `/sportspick` runs it
on demand (Manage Server).

It is an estimate from market prices, never a guarantee, and every post says so.
Needs ODDS_API_KEY (free tier at https://the-odds-api.com); without it the feature
stays off and tells you how to enable it.
"""
from __future__ import annotations

import datetime as dt
import logging

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from core import sportspick, store as store_mod

log = logging.getLogger("zafven.sports")

_NS_LAST = "sports_pick_last"   # {"date": "YYYY-MM-DD"}
_DISCLAIMER = ("estimate from market prices — not a guarantee or financial advice. 21+ "
               "(18+ where legal). never bet more than you can lose. "
               "help: 1-800-GAMBLER (US).")


def _pick_channel(guild: discord.Guild) -> discord.TextChannel | None:
    want = config.SPORTS_PICKS_CHANNEL.strip().lower()
    me = guild.me
    usable = [c for c in guild.text_channels if c.permissions_for(me).send_messages]
    exact = next((c for c in usable if c.name.lower() == want), None)
    if exact:
        return exact
    # fall back to an obviously-named betting channel
    return next((c for c in usable if "bet" in c.name.lower()), None)


def _embed(pick: sportspick.Pick) -> discord.Embed:
    when = f"<t:{int(pick.commence.timestamp())}:F>"
    if pick.has_edge:
        title, color = "🎯 today's pick", discord.Color.gold()
        verdict = f"model edge **+{pick.ev * 100:.1f}%** per unit (estimate)"
    else:
        title, color = "🎯 today's lean (no edge found)", discord.Color.dark_gold()
        verdict = (f"no positive edge on today's board — best lean is **{pick.ev * 100:+.1f}%**. "
                   "sitting out is a valid play.")
    embed = discord.Embed(
        title=title,
        description=(f"**{pick.selection}** to win\n"
                     f"{pick.away} @ {pick.home} · {pick.sport}\n{when}"),
        color=color)
    embed.add_field(name="best price", value=f"{pick.best_odds:.2f} ({pick.american}) at {pick.best_book}")
    embed.add_field(name="consensus win chance", value=f"{pick.fair_prob * 100:.1f}% (no-vig, {pick.books} books)")
    embed.add_field(name="verdict", value=verdict, inline=False)
    embed.set_footer(text=_DISCLAIMER)
    return embed


class SportsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        if config.SPORTS_PICKS_ENABLED and config.ODDS_API_KEY:
            self._daily.start()

    def cog_unload(self) -> None:
        self._daily.cancel()

    async def _make_pick(self) -> sportspick.Pick | None:
        async with aiohttp.ClientSession() as session:
            events = await sportspick.fetch_events(
                session, config.ODDS_API_KEY, config.SPORTS_PICK_SPORTS, config.SPORTS_PICK_REGION)
        return sportspick.choose(events)

    @tasks.loop(time=dt.time(hour=config.SPORTS_PICK_HOUR_UTC % 24, tzinfo=dt.timezone.utc))
    async def _daily(self) -> None:
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        targets = []
        for guild in self.bot.guilds:
            channel = _pick_channel(guild)
            if channel is None:
                continue
            try:
                s = await store_mod.get_store(guild)
            except Exception:  # noqa: BLE001
                continue
            if (s.get(_NS_LAST, {}) or {}).get("date") == today:
                continue          # already posted today (e.g. after a restart)
            targets.append((channel, s))
        if not targets:
            return
        try:
            pick = await self._make_pick()
        except PermissionError as exc:
            log.warning("sports pick disabled: %s", exc)
            return
        if pick is None:
            log.info("sports pick: no qualifying games today")
            return
        for channel, s in targets:
            try:
                await channel.send(embed=_embed(pick))
                await s.set(_NS_LAST, {"date": today})
            except discord.HTTPException as exc:
                log.info("sports pick post failed in %s: %s", channel.guild.id, exc)

    @_daily.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="sportspick", description="Run the sports-betting model now and post one pick.")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def sportspick_cmd(self, interaction: discord.Interaction) -> None:
        if not config.SPORTS_PICKS_ENABLED:
            await interaction.response.send_message("sports picks are turned off.", ephemeral=True)
            return
        if not config.ODDS_API_KEY:
            await interaction.response.send_message(
                "no odds data source yet — set `ODDS_API_KEY` (free key at the-odds-api.com) in "
                "the bot's environment, then try again.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            pick = await self._make_pick()
        except PermissionError as exc:
            await interaction.followup.send(f"❌ {exc} — check `ODDS_API_KEY`.")
            return
        if pick is None:
            await interaction.followup.send(
                "no qualifying games on the board right now (off-season, or too few books "
                "pricing them). nothing to pick.")
            return
        await interaction.followup.send(embed=_embed(pick))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SportsCog(bot))
