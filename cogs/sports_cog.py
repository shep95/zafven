"""Ava sports-betting — one sharp-style game read a day, posted to the betting channel.

Daily at 12:00 PM Eastern (SPORTS_PICK_TIME / SPORTS_PICK_TZ, daylight-saving aware):
  1. check which major sports are in season today (free) and scan their moneylines
     (1 credit per in-season sport),
  2. choose today's game with the best expected-value price — that game's sport is
     the "sport of the day" (core/sportspick.py); if nothing starts today, the next
     36 hours are used instead,
  3. pull moneyline + spread + total for just that game from every book,
  4. run the Ava analysis (core/ava.py): cross-book comparison, sharp vs retail,
     line movement, spread/ML discrepancy, total skew → winner, numeric confidence
     and one sharp angle,
  5. post it to the betting channel in every server (once per server per day).

`/sportspick` runs it on demand; `/sportspick team:<name>` reads a specific game.
Line movement is measured from the first time the bot saw each game's lines (kept
in the home server's data store), so it appears from the second look onward.

It is an estimate from market prices, never a guarantee, and every post says so.
Needs ODDS_API_KEY (https://the-odds-api.com); without it the feature stays off.
"""
from __future__ import annotations

import datetime as dt
import logging
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from core import ava, sportspick, store as store_mod

log = logging.getLogger("zafven.sports")

_NS_LAST = "sports_pick_last"        # {"date": "YYYY-MM-DD"}
_NS_BASELINE = "sports_odds_baseline"  # {event_id: first-seen lines}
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


def _zone() -> dt.tzinfo:
    try:
        return ZoneInfo(config.SPORTS_PICK_TZ or "America/New_York")
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("unknown SPORTS_PICK_TZ %r — using America/New_York", config.SPORTS_PICK_TZ)
        return ZoneInfo("America/New_York")


def _post_time() -> dt.time:
    try:
        hh, mm = (int(x) for x in (config.SPORTS_PICK_TIME or "12:00").split(":", 1))
        return dt.time(hh % 24, mm % 60)
    except ValueError:
        return dt.time(12, 0)


def is_post_window(now_local: dt.datetime) -> bool:
    """True from the post time until SPORTS_PICK_LATEST_HOUR (local time)."""
    start = _post_time()
    return (now_local.time() >= start
            and now_local.hour < max(config.SPORTS_PICK_LATEST_HOUR, start.hour + 1))


def end_of_sports_day(now_local: dt.datetime) -> dt.datetime:
    """Games that start before 4 AM local the next morning count as 'today'."""
    nxt = (now_local + dt.timedelta(days=1)).date()
    return dt.datetime.combine(nxt, dt.time(4, 0), tzinfo=now_local.tzinfo)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _embed(r: ava.AvaReport) -> discord.Embed:
    when = f"<t:{int(r.commence.timestamp())}:F>"
    sections = ava.render_sections(r)
    desc = (f"**sport of the day: {r.sport}**\n**GAME: {r.away} @ {r.home}**\n{when}\n\n"
            f"**moneyline comparison**\n{sections['moneyline']}")
    embed = discord.Embed(title="📊 ava sports-betting", description=_clip(desc, 3900),
                          color=discord.Color.gold() if r.has_edge else discord.Color.dark_gold())
    embed.add_field(name="spread", value=_clip(sections["spread"], 1024), inline=False)
    embed.add_field(name="total", value=_clip(sections["total"], 1024), inline=False)
    embed.add_field(name="🏆 winner prediction",
                    value=f"**{r.winner}** (market win chance {r.win_prob * 100:.1f}%)", inline=False)
    embed.add_field(name="confidence",
                    value=_clip(f"**{r.confidence:.0f}%** — " + "; ".join(r.confidence_reasons) + ".", 1024),
                    inline=False)
    embed.add_field(name="🎯 sharp angle", value=_clip(r.sharp_angle, 1024), inline=False)
    embed.add_field(name="not connected (not guessed)",
                    value=_clip("\n".join(f"- {n}" for n in r.not_connected), 1024), inline=False)
    embed.set_footer(text="confidence is an agreement-weighted score, not a calibrated probability. "
                          + _DISCLAIMER)
    return embed


class SportsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        if config.SPORTS_PICKS_ENABLED and config.ODDS_API_KEY:
            self._daily.start()

    def cog_unload(self) -> None:
        self._daily.cancel()

    # ── baseline (first-seen lines) for movement ────────────────────────
    def _home_guild(self) -> discord.Guild | None:
        if config.GUILD_ID:
            g = self.bot.get_guild(config.GUILD_ID)
            if g is not None:
                return g
        return self.bot.guilds[0] if self.bot.guilds else None

    async def _baseline_store(self):
        guild = self._home_guild()
        if guild is None:
            return None
        try:
            return await store_mod.get_store(guild)
        except Exception:  # noqa: BLE001 — movement is a bonus, never a blocker
            return None

    @staticmethod
    def _prune(baselines: dict) -> dict:
        now = dt.datetime.now(dt.timezone.utc)
        keep = {}
        for eid, snap in baselines.items():
            try:
                start = dt.datetime.fromisoformat(str(snap.get("commence", "")).replace("Z", "+00:00"))
            except ValueError:
                continue
            if start > now - dt.timedelta(hours=6):
                keep[eid] = snap
        return keep

    async def _make_report(self, team: str | None = None) -> tuple[ava.AvaReport | None, str]:
        async with aiohttp.ClientSession() as session:
            sports = await sportspick.active_sports(
                session, config.ODDS_API_KEY, config.SPORTS_PICK_SPORTS)
            if not sports:
                return None, "none of the major sports are in season right now — no pick today."
            events = await sportspick.fetch_events(
                session, config.ODDS_API_KEY, sports, config.SPORTS_PICK_REGION)
            if team:
                event = sportspick.find_event(events, team)
                if event is None:
                    return None, (f"no upcoming game found for **{team}** in the major sports "
                                  "in season (check spelling, or the sport may be off-season).")
            else:
                # sport of the day = the sport of today's best game; fall back to the
                # next 36 hours when nothing on today's slate qualifies.
                today_end = end_of_sports_day(dt.datetime.now(_zone()))
                pick = sportspick.choose(events, until=today_end) or sportspick.choose(events)
                if pick is None:
                    return None, ("no qualifying games on the board right now (off-season, or too "
                                  "few books pricing them). nothing to pick.")
                event = next((e for e in events if e.get("id") == pick.event_id), None)
                if event is None:
                    return None, "the chosen game dropped off the board — try again shortly."
            full = await sportspick.fetch_event_odds(
                session, config.ODDS_API_KEY, event.get("sport_key", ""), event.get("id", ""),
                config.SPORTS_PICK_REGION) or event

        store = await self._baseline_store()
        baselines = dict((store.get(_NS_BASELINE, {}) if store else {}) or {})
        report = ava.analyze(full, baselines.get(full.get("id", "")))
        # record first-seen lines: the scanned moneylines for every game, plus this
        # game's full markets — so tomorrow's read can measure movement.
        for e in events:
            if e.get("id"):
                baselines[e["id"]] = ava.merge_baseline(baselines.get(e["id"]), ava.snapshot(e))
        if full.get("id"):
            baselines[full["id"]] = ava.merge_baseline(baselines.get(full["id"]), ava.snapshot(full))
        if store is not None:
            try:
                await store.set(_NS_BASELINE, self._prune(baselines))
            except Exception:  # noqa: BLE001
                log.info("could not save odds baseline")
        if report is None:
            return None, "not enough books priced that game to compare (the spec needs at least two)."
        return report, ""

    # ── daily post (12:00 PM Eastern by default) ─────────────────────────
    # Checked every 5 minutes against local time instead of a fixed UTC hour, so it
    # follows daylight saving and still posts once if the bot restarts around noon.
    @tasks.loop(minutes=5)
    async def _daily(self) -> None:
        now_local = dt.datetime.now(_zone())
        if not is_post_window(now_local):
            return
        today = now_local.strftime("%Y-%m-%d")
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
            report, why = await self._make_report()
        except PermissionError as exc:
            log.warning("sports pick disabled: %s", exc)
            return
        if report is None:
            log.info("sports pick: %s", why)
            for _channel, s in targets:     # don't re-scan every 5 minutes on an empty day
                await s.set(_NS_LAST, {"date": today, "skipped": why[:200]})
            return
        for channel, s in targets:
            try:
                await channel.send(embed=_embed(report))
                await s.set(_NS_LAST, {"date": today})
            except discord.HTTPException as exc:
                log.info("sports pick post failed in %s: %s", channel.guild.id, exc)

    @_daily.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="sportspick",
                          description="Ava's sharp-style read of today's best game, or a team you name.")
    @app_commands.describe(team="Optional team name to analyze its next game (e.g. Lakers, Chiefs).")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def sportspick_cmd(self, interaction: discord.Interaction, team: str | None = None) -> None:
        if not config.SPORTS_PICKS_ENABLED:
            await interaction.response.send_message("sports picks are turned off.", ephemeral=True)
            return
        if not config.ODDS_API_KEY:
            await interaction.response.send_message(
                "no odds data source yet — set `ODDS_API_KEY` (key at the-odds-api.com) in "
                "the bot's environment, then try again.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            report, why = await self._make_report(team)
        except PermissionError as exc:
            await interaction.followup.send(f"❌ {exc} — check `ODDS_API_KEY`.")
            return
        if report is None:
            await interaction.followup.send(why)
            return
        await interaction.followup.send(embed=_embed(report))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SportsCog(bot))
