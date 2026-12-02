"""Today's real slate for Ava, from ESPN's public scoreboard — no API key.

ESPN's site API (site.api.espn.com) lists every game per league with team records,
venue, and a line from its odds partner: moneyline, spread and total, usually with
the OPENING and current numbers (so line movement is real, not guessed).

Two odds layouts exist in the wild and both are read:
  • legacy:  odds[0].homeTeamOdds.moneyLine / .awayTeamOdds.moneyLine, odds[0].spread,
             odds[0].overUnder
  • current: odds[0].moneyline.home.open|close.odds, odds[0].pointSpread.home.open|close.line,
             odds[0].total.over.open|close.line
Anything that can't be parsed is skipped, never filled in.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import aiohttp

log = logging.getLogger("zafven.espn")

BASE = "https://site.api.espn.com/apis/site/v2/sports"

# Major leagues Ava chooses from: (key, ESPN path, display name)
MAJOR_LEAGUES: list[tuple[str, str, str]] = [
    ("nfl", "football/nfl", "NFL"),
    ("nba", "basketball/nba", "NBA"),
    ("mlb", "baseball/mlb", "MLB"),
    ("nhl", "hockey/nhl", "NHL"),
    ("ncaaf", "football/college-football", "College Football"),
    ("ncaab", "basketball/mens-college-basketball", "College Basketball"),
    ("wnba", "basketball/wnba", "WNBA"),
    ("epl", "soccer/eng.1", "Premier League"),
    ("ucl", "soccer/uefa.champions", "Champions League"),
    ("mls", "soccer/usa.1", "MLS"),
    ("ufc", "mma/ufc", "UFC"),
]


@dataclass
class Side:
    name: str
    abbr: str = ""
    record: str = ""          # overall, e.g. "10-5"
    split: str = ""           # home record for the home side, road record for the away side
    ml_open: int | None = None
    ml_now: int | None = None
    spread_open: float | None = None
    spread_now: float | None = None


@dataclass
class Game:
    id: str
    league: str
    league_name: str
    start: datetime
    home: Side
    away: Side
    provider: str = ""
    details: str = ""                 # e.g. "LAL -3.5"
    total_open: float | None = None
    total_now: float | None = None
    venue: str = ""
    indoor: bool | None = None
    weather: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def has_odds(self) -> bool:
        return (self.home.ml_now is not None and self.away.ml_now is not None) or \
               self.home.spread_now is not None or self.total_now is not None


# ── parsing helpers ───────────────────────────────────────────────────────
def _num(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("+", "")
    if text.lower() in {"even", "ev"}:
        return 100.0
    if text.lower().startswith(("o", "u")):
        text = text[1:]
    try:
        return float(text)
    except ValueError:
        return None


def _ml(value) -> int | None:
    n = _num(value)
    if n is None or -100 < n < 100:        # american odds are <= -100 or >= +100
        return None
    return int(round(n))


def _pair(obj: dict | None, key: str) -> tuple[object, object]:
    """(open, close) values of obj[open|close][key] from the current ESPN layout."""
    if not isinstance(obj, dict):
        return None, None
    o = (obj.get("open") or {}).get(key) if isinstance(obj.get("open"), dict) else None
    c = (obj.get("close") or {}).get(key) if isinstance(obj.get("close"), dict) else None
    if c is None and isinstance(obj.get("current"), dict):
        c = obj["current"].get(key)
    return o, c


def _records(comp: dict, home: bool) -> tuple[str, str]:
    overall = split = ""
    for r in comp.get("records") or comp.get("record") or []:
        if not isinstance(r, dict):
            continue
        kind = f"{r.get('type', '')} {r.get('name', '')}".lower()
        summary = r.get("summary") or ""
        if not overall and ("total" in kind or "overall" in kind or "ytd" in kind):
            overall = summary
        elif home and "home" in kind:
            split = summary
        elif not home and ("road" in kind or "away" in kind):
            split = summary
    return overall, split


def parse_event(event: dict, league: str, league_name: str) -> Game | None:
    try:
        comp = (event.get("competitions") or [])[0]
        state = ((event.get("status") or {}).get("type") or {}).get("state", "pre")
        if state != "pre":
            return None                       # in progress or final — too late to pick
        start = datetime.fromisoformat(str(event["date"]).replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        sides: dict[str, Side] = {}
        for c in comp.get("competitors") or []:
            team = c.get("team") or c.get("athlete") or {}
            where = c.get("homeAway") or ("home" if not sides else "away")
            rec, split = _records(c, where == "home")
            sides[where] = Side(name=team.get("displayName") or team.get("name") or "?",
                                abbr=team.get("abbreviation") or "", record=rec, split=split)
        if "home" not in sides or "away" not in sides:
            return None
    except (KeyError, IndexError, TypeError, ValueError):
        return None

    game = Game(id=str(event.get("id", "")), league=league, league_name=league_name,
                start=start, home=sides["home"], away=sides["away"])
    venue = comp.get("venue") or {}
    game.venue = venue.get("fullName") or ""
    game.indoor = venue.get("indoor") if isinstance(venue.get("indoor"), bool) else None
    weather = event.get("weather") or comp.get("weather") or {}
    if isinstance(weather, dict) and weather.get("displayValue"):
        temp = weather.get("temperature")
        game.weather = f"{weather['displayValue']}" + (f", {temp}°F" if temp is not None else "")
    for n in comp.get("notes") or []:
        if isinstance(n, dict) and n.get("headline"):
            game.notes.append(n["headline"])

    odds_list = comp.get("odds") or []
    odds = odds_list[0] if odds_list and isinstance(odds_list[0], dict) else {}
    if odds:
        game.provider = ((odds.get("provider") or {}).get("name") or "").strip()
        game.details = odds.get("details") or ""
        # legacy layout
        h_old, a_old = odds.get("homeTeamOdds") or {}, odds.get("awayTeamOdds") or {}
        game.home.ml_now = _ml(h_old.get("moneyLine"))
        game.away.ml_now = _ml(a_old.get("moneyLine"))
        spread = _num(odds.get("spread"))
        if spread is not None:
            game.home.spread_now, game.away.spread_now = spread, -spread
        game.total_now = _num(odds.get("overUnder"))
        # current layout (open + close) — preferred when present
        ml = odds.get("moneyline") or {}
        for side_key, side in (("home", game.home), ("away", game.away)):
            o, c = _pair(ml.get(side_key), "odds")
            side.ml_open = _ml(o)
            if _ml(c) is not None:
                side.ml_now = _ml(c)
            o, c = _pair((odds.get("pointSpread") or {}).get(side_key), "line")
            side.spread_open = _num(o)
            if _num(c) is not None:
                side.spread_now = _num(c)
        o, c = _pair((odds.get("total") or {}).get("over"), "line")
        game.total_open = _num(o)
        if _num(c) is not None:
            game.total_now = _num(c)
    return game


# ── fetching ─────────────────────────────────────────────────────────────
async def _fetch_league(session: aiohttp.ClientSession, stamp: str, key: str, path: str,
                        name: str) -> list[Game]:
    params = {"dates": stamp}
    if key == "ncaab":
        params.update(groups="50", limit="300")    # all Division I, not just featured games
    elif key == "ncaaf":
        params.update(groups="80", limit="300")    # all FBS, not just the top 25
    try:
        async with session.get(f"{BASE}/{path}/scoreboard", params=params,
                               timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status != 200:
                log.info("espn %s -> %s", key, r.status)
                return []
            data = await r.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        log.info("espn %s failed: %s", key, exc)
        return []
    events = data.get("events") if isinstance(data, dict) else None
    parsed = [g for g in (parse_event(e, key, name) for e in events or [] if isinstance(e, dict)) if g]
    log.info("espn %s: %d upcoming game(s), %d with odds", key, len(parsed),
             sum(1 for g in parsed if g.has_odds))
    return parsed


async def fetch_slate(session: aiohttp.ClientSession, day: datetime,
                      leagues: list[tuple[str, str, str]] | None = None) -> list[Game]:
    """All not-yet-started games on `day` (local date) across the major leagues,
    fetched in parallel. A league that fails is skipped, never guessed."""
    stamp = day.strftime("%Y%m%d")
    results = await asyncio.gather(
        *(_fetch_league(session, stamp, key, path, name) for key, path, name in leagues or MAJOR_LEAGUES),
        return_exceptions=True)
    games: list[Game] = []
    for res in results:
        if isinstance(res, list):
            games.extend(res)
        else:
            log.info("espn league fetch crashed: %r", res)
    return games


def upcoming(games: list[Game], now: datetime | None = None, lead_minutes: int = 30,
             until: datetime | None = None) -> list[Game]:
    now = now or datetime.now(timezone.utc)
    out = [g for g in games if g.start >= now + timedelta(minutes=lead_minutes)
           and (until is None or g.start <= until)]
    return sorted(out, key=lambda g: g.start)


def find(games: list[Game], query: str) -> Game | None:
    q = query.strip().lower()
    hits = [g for g in games if q and (q in g.home.name.lower() or q in g.away.name.lower()
                                       or q == g.home.abbr.lower() or q == g.away.abbr.lower())]
    return min(hits, key=lambda g: g.start) if hits else None


# ── describing a game to the model (real values only) ────────────────────
def _fmt_ml(v: int | None) -> str:
    return "n/a" if v is None else (f"+{v}" if v > 0 else str(v))


def _fmt_pt(v: float | None) -> str:
    return "n/a" if v is None else f"{v:+g}"


def describe(g: Game) -> str:
    def side(s: Side, where: str) -> str:
        bits = [f"{where}: {s.name}"]
        if s.record:
            bits.append(f"record {s.record}" + (f" ({'home' if where == 'HOME' else 'road'} {s.split})"
                                                if s.split else ""))
        ml = _fmt_ml(s.ml_now)
        if s.ml_open is not None and s.ml_open != s.ml_now:
            ml = f"{_fmt_ml(s.ml_open)} (open) → {ml} (now)"
        bits.append(f"moneyline {ml}")
        if s.spread_now is not None:
            sp = _fmt_pt(s.spread_now)
            if s.spread_open is not None and s.spread_open != s.spread_now:
                sp = f"{_fmt_pt(s.spread_open)} (open) → {sp} (now)"
            bits.append(f"spread {sp}")
        return " | ".join(bits)

    lines = [f"[{g.id}] {g.league_name}: {g.away.name} @ {g.home.name}, "
             f"starts {g.start.strftime('%Y-%m-%d %H:%M UTC')}",
             "  " + side(g.away, "AWAY"), "  " + side(g.home, "HOME")]
    if g.total_now is not None:
        tot = f"{g.total_now:g}"
        if g.total_open is not None and g.total_open != g.total_now:
            tot = f"{g.total_open:g} (open) → {tot} (now)"
        lines.append(f"  total (over/under): {tot}")
    extra = []
    if g.provider:
        extra.append(f"line source: {g.provider} (single book)")
    if g.venue:
        extra.append(f"venue: {g.venue}" + (" (indoor)" if g.indoor else " (outdoor)" if g.indoor is False else ""))
    if g.weather:
        extra.append(f"weather: {g.weather}")
    extra.extend(g.notes[:2])
    if extra:
        lines.append("  " + " | ".join(extra))
    return "\n".join(lines)
