"""Daily sports pick — consensus de-vig + line shopping (expected-value) model.

For each upcoming game (moneyline / head-to-head), every sportsbook's prices carry a
margin (the 'vig'). Remove it proportionally to get that book's fair probabilities,
average across books for a consensus fair probability, then find the best price any
book offers. Expected value of a 1-unit bet:

    EV = fair_probability × best_decimal_odds − 1

The pick is the single outcome with the highest EV, among games starting soon,
backed by enough books, and not a lottery longshot. If nothing has a positive edge,
the strongest 'lean' is returned and labelled as having no edge.

This is a statistical ESTIMATE from market prices — not a guarantee. Data source:
The Odds API (https://the-odds-api.com), key in ODDS_API_KEY.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

log = logging.getLogger("zafven.sportspick")

API_BASE = "https://api.the-odds-api.com/v4"
MIN_BOOKS = 4             # consensus needs several independent books
MIN_FAIR_PROB = 0.25      # skip lottery longshots where model error dominates
WINDOW_HOURS = 36         # only games starting within this window
MIN_LEAD_MINUTES = 30     # and not about to start


@dataclass
class Pick:
    sport: str
    home: str
    away: str
    commence: datetime
    selection: str
    fair_prob: float        # consensus no-vig win probability (estimate)
    best_odds: float        # best decimal price available
    best_book: str
    ev: float               # expected value per unit staked (estimate)
    books: int
    event_id: str = ""
    sport_key: str = ""

    @property
    def has_edge(self) -> bool:
        return self.ev > 0

    @property
    def american(self) -> str:
        d = self.best_odds
        if d >= 2.0:
            return f"+{round((d - 1) * 100)}"
        return f"{round(-100 / (d - 1))}"


def _fair_probs(outcomes: list[dict]) -> dict[str, float] | None:
    """Proportional de-vig of one book's moneyline: q_i = 1/price, p_i = q_i / Σq."""
    try:
        implied = {o["name"]: 1.0 / float(o["price"]) for o in outcomes if float(o["price"]) > 1.0}
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    total = sum(implied.values())
    if len(implied) < 2 or total <= 0:
        return None
    return {k: v / total for k, v in implied.items()}


def evaluate_event(event: dict, now: datetime | None = None) -> list[Pick]:
    """Every candidate pick in one event (one per outcome), or [] if it doesn't qualify."""
    now = now or datetime.now(timezone.utc)
    try:
        start = datetime.fromisoformat(event["commence_time"].replace("Z", "+00:00"))
    except (KeyError, ValueError, AttributeError):
        return []
    if not (now + timedelta(minutes=MIN_LEAD_MINUTES) <= start <= now + timedelta(hours=WINDOW_HOURS)):
        return []

    fair_samples: dict[str, list[float]] = {}
    best: dict[str, tuple[float, str]] = {}
    books = 0
    for bm in event.get("bookmakers", []) or []:
        market = next((m for m in bm.get("markets", []) or [] if m.get("key") == "h2h"), None)
        if not market:
            continue
        outcomes = market.get("outcomes", []) or []
        fair = _fair_probs(outcomes)
        if not fair:
            continue
        books += 1
        for name, p in fair.items():
            fair_samples.setdefault(name, []).append(p)
        for o in outcomes:
            price = float(o.get("price", 0) or 0)
            if price > best.get(o["name"], (0.0, ""))[0]:
                best[o["name"]] = (price, bm.get("title") or bm.get("key", "?"))
    if books < MIN_BOOKS:
        return []

    picks = []
    for name, samples in fair_samples.items():
        p = sum(samples) / len(samples)
        if p < MIN_FAIR_PROB or name not in best:
            continue
        price, book = best[name]
        picks.append(Pick(
            sport=event.get("sport_title") or event.get("sport_key", ""),
            home=event.get("home_team", ""), away=event.get("away_team", ""),
            commence=start, selection=name, fair_prob=p, best_odds=price,
            best_book=book, ev=p * price - 1.0, books=books,
            event_id=event.get("id", ""), sport_key=event.get("sport_key", "")))
    return picks


def choose(events: list[dict], now: datetime | None = None,
           until: datetime | None = None) -> Pick | None:
    """The single highest-EV pick across all events (a 'lean' if none is positive).
    With `until`, only games starting before it count (e.g. "today's games")."""
    candidates = [p for e in events for p in evaluate_event(e, now)
                  if until is None or p.commence <= until]
    if not candidates:
        return None
    return max(candidates, key=lambda p: (p.ev, p.books))


async def active_sports(session: aiohttp.ClientSession, api_key: str,
                        wanted: list[str]) -> list[str]:
    """Which of `wanted` are in season right now. The /sports endpoint costs no
    credits. On any failure, fall back to scanning everything wanted."""
    try:
        async with session.get(f"{API_BASE}/sports", params={"apiKey": api_key},
                               timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status == 401:
                raise PermissionError("the odds api rejected the key (401)")
            if r.status != 200:
                return list(wanted)
            data = await r.json()
    except (aiohttp.ClientError, TimeoutError):
        return list(wanted)
    active = {s.get("key") for s in data if isinstance(s, dict) and s.get("active")}
    return [k for k in wanted if k in active]


async def fetch_events(session: aiohttp.ClientSession, api_key: str, sports: list[str],
                       region: str = "us") -> list[dict]:
    """Pull moneyline odds for each sport. Off-season sports just return nothing."""
    events: list[dict] = []
    for sport in sports:
        url = f"{API_BASE}/sports/{sport}/odds"
        params = {"apiKey": api_key, "regions": region, "markets": "h2h",
                  "oddsFormat": "decimal", "dateFormat": "iso"}
        try:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status == 401:
                    raise PermissionError("the odds api rejected the key (401)")
                if r.status != 200:
                    log.info("odds api %s -> %s", sport, r.status)
                    continue
                left = r.headers.get("x-requests-remaining")
                if left is not None:
                    log.info("odds api quota remaining: %s", left)
                data = await r.json()
                if isinstance(data, list):
                    events.extend(data)
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.info("odds api %s failed: %s", sport, exc)
    return events


def find_event(events: list[dict], query: str, now: datetime | None = None) -> dict | None:
    """The soonest upcoming event whose home or away team matches `query`."""
    now = now or datetime.now(timezone.utc)
    q = query.strip().lower()
    if not q:
        return None
    hits = []
    for e in events:
        teams = f"{e.get('home_team', '')} | {e.get('away_team', '')}".lower()
        if q not in teams:
            continue
        try:
            start = datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
        except (KeyError, ValueError, AttributeError):
            continue
        if start > now:
            hits.append((start, e))
    return min(hits, key=lambda h: h[0])[1] if hits else None


async def fetch_event_odds(session: aiohttp.ClientSession, api_key: str, sport_key: str,
                           event_id: str, region: str = "us") -> dict | None:
    """Moneyline + spread + total for ONE game (costs markets x regions credits)."""
    url = f"{API_BASE}/sports/{sport_key}/events/{event_id}/odds"
    params = {"apiKey": api_key, "regions": region, "markets": "h2h,spreads,totals",
              "oddsFormat": "decimal", "dateFormat": "iso"}
    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=20)) as r:
            if r.status == 401:
                raise PermissionError("the odds api rejected the key (401)")
            if r.status != 200:
                log.info("odds api event %s -> %s", event_id, r.status)
                return None
            data = await r.json()
            return data if isinstance(data, dict) else None
    except (aiohttp.ClientError, TimeoutError) as exc:
        log.info("odds api event %s failed: %s", event_id, exc)
        return None
