"""Ava sports-betting — one game read a day, posted to the betting channel.

Daily at 12:00 PM Eastern (SPORTS_PICK_TIME / SPORTS_PICK_TZ, daylight-saving aware),
once per server per day. `/sportspick` runs it on demand; `/sportspick team:<name>`
reads that team's next game.

Default — no odds key needed (Ava's mind):
  1. pull today's real slate from ESPN's public scoreboard for every major league
     (games, lines from ESPN's odds partner incl. where they opened, team records),
  2. hand it to Mistral running the Aureon skill + the Ava method (core/ava_mind.py),
     which picks the sport/game of the day and returns winner, confidence, Aureon's
     own fundamentals-only win probability, projected total, insights, sharp angle,
  3. validate the reply against the real data, render the real lines ourselves, post.

Optional upgrade — ODDS_API_KEY set: the multi-book engine (core/sportspick.py +
core/ava.py) compares every sportsbook, sharp vs retail, with measured movement.

Always an estimate, never a guarantee, and every post says so.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from core import ava, ava_mind, espn, sportspick, store as store_mod
from core.model_gateway import GatewayError
from core.resilience import guarded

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


def _ml(v: int | None) -> str:
    return "n/a" if v is None else (f"+{v}" if v > 0 else str(v))


def _moved(open_v, now_v, fmt) -> str:
    return f"{fmt(open_v)} → {fmt(now_v)}" if open_v is not None and open_v != now_v else fmt(now_v)


def _mind_embed(r: ava_mind.AvaRead) -> discord.Embed:
    """Ava's read: real lines rendered from ESPN data + Ava's (Mistral/Aureon) analysis."""
    g = r.game
    when = f"<t:{int(g.start.timestamp())}:F>"
    pt = lambda v: "n/a" if v is None else f"{v:+g}"          # noqa: E731
    desc = (f"**sport of the day: {g.league_name}**" + (f" — {r.sport_reason}" if r.sport_reason else "")
            + f"\n**GAME: {g.away.name} @ {g.home.name}**\n{when}")
    if g.away.record or g.home.record:
        desc += f"\nrecords: {g.away.name} {g.away.record or 'n/a'} · {g.home.name} {g.home.record or 'n/a'}"
    embed = discord.Embed(title="📊 ava sports-betting", description=_clip(desc, 3900),
                          color=discord.Color.gold())
    book = g.provider or "posted line"
    ml = (f"- {book}: {g.away.name} {_moved(g.away.ml_open, g.away.ml_now, _ml)}, "
          f"{g.home.name} {_moved(g.home.ml_open, g.home.ml_now, _ml)}")
    if r.market_prob is not None:
        ml += f"\n- market (no-vig): {r.winner} {r.market_prob * 100:.1f}%"
    embed.add_field(name="moneyline", value=_clip(f"{ml}\n→ {r.ml_insight}", 1024), inline=False)
    if g.home.spread_now is not None:
        sp = (f"- {book}: {g.away.name} {_moved(g.away.spread_open, g.away.spread_now, pt)}, "
              f"{g.home.name} {_moved(g.home.spread_open, g.home.spread_now, pt)}")
        embed.add_field(name="spread", value=_clip(f"{sp}\n→ {r.spread_insight}", 1024), inline=False)
    if g.total_now is not None:
        tot = f"- {book}: {_moved(g.total_open, g.total_now, lambda v: f'{v:g}')}"
        if r.projected_total is not None:
            tot += f"\n- aureon's projected total: {r.projected_total:g}"
        embed.add_field(name="total", value=_clip(f"{tot}\n→ {r.total_insight}", 1024), inline=False)
    embed.add_field(name="🏆 winner prediction", value=f"**{r.winner}**", inline=False)
    conf = f"**{r.confidence}%** — {r.confidence_reason}"
    if r.aureon_prob is not None:
        market = f"{r.market_prob * 100:.0f}%" if r.market_prob is not None else "n/a"
        conf += f"\naureon's derived win probability: **{r.aureon_prob}%** vs market {market}"
    embed.add_field(name="confidence", value=_clip(conf, 1024), inline=False)
    embed.add_field(name="🎯 sharp angle", value=_clip(r.sharp_angle or "no clear angle — small stake or pass.", 1024),
                    inline=False)
    embed.set_footer(text=("ava (mistral · aureon skill) reasoning over ESPN's real lines from one book. "
                           "no injury/news or betting-split feed, so none is claimed. " + _DISCLAIMER))
    return embed


class SportsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._retry_at: float = 0.0           # after a failed read, don't retry before this
        self._fail_streak = 0
        if config.SPORTS_PICKS_ENABLED:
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

    # ── which brain makes the read ────────────────────────────────────────
    @staticmethod
    def available() -> str:
        if config.ODDS_API_KEY:
            return ""
        if config.MISTRAL_API_KEY:
            return ""
        return ("ava runs on Mistral (the aureon skill) — `MISTRAL_API_KEY` isn't set on the host "
                "yet, so she can't make a read.")

    async def _make_read(self, team: str | None = None) -> tuple[discord.Embed | None, str]:
        if config.ODDS_API_KEY:
            report, why = await self._make_report(team)
            return (_embed(report) if report else None), why
        return await self._mind_read(team)

    async def _mind_read(self, team: str | None) -> tuple[discord.Embed | None, str]:
        zone = _zone()
        now_local = dt.datetime.now(zone)
        async with aiohttp.ClientSession() as session:
            games = await espn.fetch_slate(session, now_local)
            ahead = espn.upcoming(games, until=end_of_sports_day(now_local))
            if team or not ahead:
                tomorrow = await espn.fetch_slate(session, now_local + dt.timedelta(days=1))
                games += tomorrow
                if not ahead:
                    ahead = espn.upcoming(games)
        if team:
            focus = espn.find(espn.upcoming(games), team)
            if focus is None:
                return None, (f"no upcoming game found for **{team}** today or tomorrow in the major "
                              "leagues (check spelling — the sport may be off-season).")
            if not focus.has_odds:
                return None, f"{focus.away.name} @ {focus.home.name} has no line posted yet — try closer to game time."
            read = await ava_mind.read_slate(self.bot.gateway, [focus], focus=focus)
        else:
            if not ava_mind.build_slate(ahead):
                return None, "no major-league games with posted lines today — no pick."
            read = await ava_mind.read_slate(self.bot.gateway, ahead)
        return _mind_embed(read), ""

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
    @guarded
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
        if self.available():
            return
        if time.monotonic() < self._retry_at:
            return            # a recent read failed — backing off before trying again
        try:
            embed, why = await self._make_read()
        except (PermissionError, GatewayError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            # back off 10, 20, 40 min (max 60) so a setup problem (no AI plan, bad key)
            # isn't hammered every 5 minutes, yet the post still goes out the same day
            # once it's fixed
            self._fail_streak += 1
            wait = min(60, 10 * 2 ** (self._fail_streak - 1))
            self._retry_at = time.monotonic() + wait * 60
            log.warning("ava read failed (retry in %d min): %s", wait, exc)
            return
        self._fail_streak = 0
        if embed is None:
            log.info("sports pick: %s", why)
            for _channel, s in targets:     # don't re-scan every 5 minutes on an empty day
                await s.set(_NS_LAST, {"date": today, "skipped": why[:200]})
            return
        for channel, s in targets:
            try:
                await channel.send(embed=embed)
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
        missing = self.available()
        if missing:
            await interaction.response.send_message(missing, ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            embed, why = await self._make_read(team)
        except PermissionError as exc:
            await interaction.followup.send(f"❌ {exc} — check `ODDS_API_KEY`.")
            return
        except GatewayError as exc:
            await interaction.followup.send(f"❌ ava couldn't make a read right now: {exc}")
            return
        if embed is None:
            await interaction.followup.send(why)
            return
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SportsCog(bot))
