"""Ava sports-betting — a sharp-bettor style read of ONE game from market odds.

Implements the "Ava Sports-Betting" spec (brains/ava_sports.md) with the data the
bot can actually get: moneyline, point spread and total prices from every book in
The Odds API feed, split into "retail" (public-volume) and "sharp" (low-margin /
market-making) books.

  moneyline  → cross-book comparison, no-vig win probability, sharp-vs-retail price
               gap, line movement since the bot first saw the game, best price + EV.
  spread     → expected margin, spread-vs-moneyline discrepancy (normal margin model),
               cheapest juice, spread movement.
  total      → consensus total, range, over/under juice skew, total movement.
  synthesis  → winner, a numeric confidence score with the reasons behind it, and one
               "sharp angle".

Every insight carries its most probable underlying mechanism, worded as an
inference ("likely …"), never as fact. Inputs the spec asks for that have no feed
here — public-vs-sharp betting splits (Action Network/VSiN), injuries, rest, weather
and team-efficiency ratings — are listed as NOT CONNECTED, and Aureon's fundamentals
probability is not computed rather than guessed. Pure functions: no network, no LLM.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone

# Low-margin / market-making books whose prices professionals respect. BetOnline and
# its LowVig brand are in the Odds API "us" region; Pinnacle and the exchanges need
# the "eu"/"uk" regions. Keys that the feed doesn't carry are simply never seen.
SHARP_BOOKS = {
    "pinnacle", "circasports", "bet365", "betonlineag", "lowvig", "betcris",
    "betfair_ex_eu", "betfair_ex_uk", "betfair_ex_au", "matchbook", "smarkets",
}
RETAIL_BOOKS = {
    "draftkings", "fanduel", "betmgm", "williamhill_us", "espnbet", "betrivers",
    "fanatics", "hardrockbet", "ballybet", "betparx", "fliff", "bovada", "mybookieag",
    "betus", "superbook", "unibet_us", "windcreek", "si_sportsbook", "wynnbet",
}

# Standard deviation of the final margin around the spread, by sport (points). Used
# to translate a spread into the win probability it implies: P(win) = Φ(|spread|/σ).
# Only sports where a points spread is the main market are modelled.
SPREAD_SIGMA = {
    "americanfootball_nfl": 13.5,
    "americanfootball_ncaaf": 16.0,
    "basketball_nba": 12.0,
    "basketball_ncaab": 10.5,
    "basketball_wnba": 11.0,
}

MAX_BOOKS_SHOWN = 8
GAP = 0.015          # sharp-vs-retail no-vig gap worth reporting (1.5 pts)
MOVE = 0.01          # consensus move worth reporting (1 pt of win probability)
DISCREPANCY = 0.04   # spread-implied vs moneyline gap worth reporting (4 pts)


def tier(book_key: str) -> str:
    if book_key in SHARP_BOOKS:
        return "sharp"
    if book_key in RETAIL_BOOKS:
        return "retail"
    return "other"


def american(decimal_odds: float) -> str:
    if decimal_odds <= 1.0:
        return "n/a"
    if decimal_odds >= 2.0:
        return f"+{round((decimal_odds - 1) * 100)}"
    return f"{round(-100 / (decimal_odds - 1))}"


def fair_american(prob: float) -> str:
    return american(1.0 / prob) if 0 < prob < 1 else "n/a"


def _phi(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _pct(p: float) -> str:
    return f"{p * 100:.1f}%"


def _pt(point: float) -> str:
    return f"{point:+g}"


@dataclass
class BookLine:
    key: str
    title: str
    tier: str
    ml: dict[str, float] = field(default_factory=dict)              # team -> decimal price
    fair: dict[str, float] = field(default_factory=dict)            # team -> no-vig prob
    spread: dict[str, tuple[float, float]] = field(default_factory=dict)  # team -> (point, price)
    total: tuple[float, float, float] | None = None                 # (point, over, under)


@dataclass
class AvaReport:
    event_id: str
    sport_key: str
    sport: str
    home: str
    away: str
    commence: datetime
    books: list[BookLine]
    winner: str
    loser: str
    win_prob: float
    best_price: float
    best_book: str
    ev: float
    confidence: float
    confidence_reasons: list[str]
    ml_insights: list[str]
    ml_outlook: str
    spread_insights: list[str]
    spread_outlook: str
    total_insights: list[str]
    sharp_angle: str
    not_connected: list[str]
    baseline_time: str = ""

    @property
    def has_edge(self) -> bool:
        return self.ev > 0


# ── parsing ──────────────────────────────────────────────────────────────
def _no_vig(prices: dict[str, float]) -> dict[str, float]:
    implied = {k: 1.0 / v for k, v in prices.items() if v > 1.0}
    total = sum(implied.values())
    if len(implied) < 2 or total <= 0:
        return {}
    return {k: v / total for k, v in implied.items()}


def parse_books(event: dict) -> list[BookLine]:
    teams = {event.get("home_team"), event.get("away_team")}
    out: list[BookLine] = []
    for bm in event.get("bookmakers", []) or []:
        key = bm.get("key", "")
        line = BookLine(key=key, title=bm.get("title") or key, tier=tier(key))
        for market in bm.get("markets", []) or []:
            outcomes = market.get("outcomes", []) or []
            try:
                if market.get("key") == "h2h":
                    prices = {o["name"]: float(o["price"]) for o in outcomes if o.get("name") in teams}
                    if len(prices) == 2:
                        line.ml = prices
                        line.fair = _no_vig(prices)
                elif market.get("key") == "spreads":
                    sp = {o["name"]: (float(o["point"]), float(o["price"]))
                          for o in outcomes if o.get("name") in teams and o.get("point") is not None}
                    if len(sp) == 2:
                        line.spread = sp
                elif market.get("key") == "totals":
                    over = next((o for o in outcomes if o.get("name") == "Over"), None)
                    under = next((o for o in outcomes if o.get("name") == "Under"), None)
                    if over and under and over.get("point") is not None:
                        line.total = (float(over["point"]), float(over["price"]), float(under["price"]))
            except (KeyError, TypeError, ValueError):
                continue
        if line.ml or line.spread or line.total:
            out.append(line)
    # sharp books first, then retail, then the rest — the comparison reads top-down
    order = {"sharp": 0, "retail": 1, "other": 2}
    out.sort(key=lambda b: (order[b.tier], b.title.lower()))
    return out


def snapshot(event: dict) -> dict:
    """The lines we'd compare against later to measure movement."""
    now = datetime.now(timezone.utc).isoformat(timespec="minutes")
    snap: dict = {"commence": event.get("commence_time", "")}
    books = parse_books(event)
    ml = {b.key: b.ml for b in books if b.ml}
    sp = {b.key: {t: p for t, (p, _price) in b.spread.items()} for b in books if b.spread}
    tot = {b.key: b.total[0] for b in books if b.total}
    if ml:
        snap["ml"] = {"ts": now, "books": ml}
    if sp:
        snap["spread"] = {"ts": now, "books": sp}
    if tot:
        snap["total"] = {"ts": now, "books": tot}
    return snap


def merge_baseline(old: dict | None, new: dict) -> dict:
    """Keep the FIRST observation of each market (an opening-style baseline)."""
    merged = dict(old or {})
    for market in ("ml", "spread", "total"):
        if market not in merged and market in new:
            merged[market] = new[market]
    merged["commence"] = new.get("commence") or merged.get("commence", "")
    return merged


# ── analysis ─────────────────────────────────────────────────────────────
def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def _consensus_fair(books: list[BookLine]) -> dict[str, float]:
    samples: dict[str, list[float]] = {}
    for b in books:
        for team, p in b.fair.items():
            samples.setdefault(team, []).append(p)
    return {t: _mean(v) for t, v in samples.items() if v}


def _since(ts: str) -> str:
    try:
        when = datetime.fromisoformat(ts)
        return f"<t:{int(when.timestamp())}:R>"
    except (TypeError, ValueError):
        return "earlier"


def analyze(event: dict, baseline: dict | None = None) -> AvaReport | None:
    try:
        commence = datetime.fromisoformat(event["commence_time"].replace("Z", "+00:00"))
    except (KeyError, ValueError, AttributeError):
        return None
    home, away = event.get("home_team", ""), event.get("away_team", "")
    sport_key = event.get("sport_key", "")
    books = parse_books(event)
    ml_books = [b for b in books if b.fair]
    if len(ml_books) < 2:
        return None  # the spec needs at least two books

    consensus = _consensus_fair(ml_books)
    winner = max(consensus, key=consensus.get)
    loser = home if winner == away else away
    p = consensus[winner]
    per_book = [b.fair[winner] for b in ml_books if winner in b.fair]
    sharp = [b for b in ml_books if b.tier == "sharp"]
    retail = [b for b in ml_books if b.tier == "retail"]

    conf = p * 100
    reasons: list[str] = [f"market no-vig win chance {_pct(p)} across {len(ml_books)} books"]
    ml_ins: list[str] = []
    angles: list[tuple[int, str]] = []

    # dispersion / outlier book
    sd = statistics.pstdev(per_book) if len(per_book) > 1 else 0.0
    if len(ml_books) >= 4 and sd < 0.012:
        conf += 3
        reasons.append("tight agreement across books (+3)")
    elif sd > 0.035:
        conf -= 4
        reasons.append("books disagree on the price (−4)")
    if len(ml_books) < 4:
        conf -= 3
        reasons.append(f"only {len(ml_books)} books priced it (−3)")
    outlier = max(ml_books, key=lambda b: abs(b.fair.get(winner, p) - p))
    if abs(outlier.fair.get(winner, p) - p) >= 0.03:
        ml_ins.append(
            f"{outlier.title} is the outlier on {winner} ({american(outlier.ml[winner])}, "
            f"{_pct(outlier.fair[winner])} vs {_pct(p)} consensus) — likely a stale line that "
            "hasn't moved yet, or the book shading toward its own customers' side.")

    # sharp vs retail
    if sharp and retail:
        sp_p = _mean([b.fair[winner] for b in sharp])
        rt_p = _mean([b.fair[winner] for b in retail])
        gap = sp_p - rt_p
        sharp_ml = american(_mean([b.ml[winner] for b in sharp]))
        retail_ml = american(_mean([b.ml[winner] for b in retail]))
        if gap >= GAP:
            conf += 4
            reasons.append("sharp books price the winner stronger than retail (+4)")
            ml_ins.append(
                f"sharper ML on {winner}: {sharp_ml} at sharp books vs {retail_ml} at retail "
                f"({_pct(sp_p)} vs {_pct(rt_p)}) — likely professional money or a sharper "
                f"model backing {winner}.")
            angles.append((3, f"sharp books lean {winner} harder than the public books — "
                              f"{winner} ML, best at {_best(ml_books, winner)[1]}."))
        elif gap <= -GAP:
            conf -= 4
            reasons.append("sharp books are lower on the winner than retail (−4)")
            ml_ins.append(
                f"retail is higher on {winner} than sharp books ({retail_ml} vs {sharp_ml}) — "
                f"likely public money inflating the favorite; sharp value may sit with {loser}.")
            angles.append((3, f"retail is inflating {winner}; the sharp side is {loser} "
                              f"(best {american(_best(ml_books, loser)[0])} at {_best(ml_books, loser)[1]})."))
        else:
            ml_ins.append(f"sharp and retail books agree on {winner} ({sharp_ml} vs {retail_ml}).")
    elif not sharp:
        ml_ins.append("no sharp book in today's feed — sharp-vs-retail comparison skipped "
                      "(add the `eu` region for Pinnacle).")

    # movement since the bot first saw this game
    base_ml = ((baseline or {}).get("ml") or {})
    if base_ml.get("books"):
        then = _consensus_fair([BookLine(k, k, tier(k), ml=v, fair=_no_vig(v))
                                for k, v in base_ml["books"].items() if len(v) == 2])
        if winner in then:
            move = p - then[winner]
            moved_books = []
            for b in ml_books:
                old = base_ml["books"].get(b.key, {}).get(winner)
                if old and abs(old - b.ml[winner]) > 1e-9:
                    moved_books.append((b, old))
            sharp_moved = sum(1 for b, _ in moved_books if b.tier == "sharp")
            example = ""
            if moved_books:
                b, old = moved_books[0]
                example = f" (e.g. {b.title} {american(old)} → {american(b.ml[winner])})"
            if move >= MOVE:
                conf += 3
                reasons.append("line has moved toward the winner (+3)")
                why = ("likely sharp/institutional action — sharp books moved"
                       if sharp_moved else "likely public money or fresh news (injury/lineup)")
                ml_ins.append(f"confidence rising on {winner}: {_pct(then[winner])} → {_pct(p)} "
                              f"since {_since(base_ml.get('ts', ''))}{example} — {why}.")
            elif move <= -MOVE:
                conf -= 3
                reasons.append("line has moved against the winner (−3)")
                ml_ins.append(f"{loser}'s odds are shrinking: {winner} {_pct(then[winner])} → "
                              f"{_pct(p)} since {_since(base_ml.get('ts', ''))}{example} — likely "
                              f"growing sharp interest or value seen in {loser}.")
            else:
                ml_ins.append(f"moneyline steady since {_since(base_ml.get('ts', ''))}.")
    else:
        ml_ins.append("first look at this game — line movement is measured from now on.")

    # best price + EV
    best_price, best_book = _best(ml_books, winner)
    ev = p * best_price - 1.0
    if ev > 0:
        ml_ins.append(f"best price {american(best_price)} at {best_book} beats the no-vig fair "
                      f"price {fair_american(p)} → +{ev * 100:.1f}% expected value (estimate).")
        angles.append((2, f"{winner} ML {american(best_price)} at {best_book} is a +EV price "
                          f"({ev * 100:+.1f}% vs fair {fair_american(p)})."))

    if p >= 0.70:
        ml_outlook = f"{winner} is strongly favored to win outright."
    elif p >= 0.58:
        ml_outlook = f"{winner} is favored to win outright."
    else:
        ml_outlook = f"near coin-flip — {winner} by a slim margin."

    # ── spread ──
    sp_ins: list[str] = []
    sp_books = [b for b in books if b.spread]
    sp_outlook = ""
    if sp_books:
        fav_pts = [min(b.spread.values(), key=lambda v: v[0])[0] for b in sp_books]
        fav_team = _spread_favorite(sp_books)
        dog_team = home if fav_team == away else away
        line_pt = statistics.median(fav_pts)
        margin = abs(line_pt)
        sp_outlook = f"market expects {fav_team} by about {margin:g}."
        same = [b for b in sp_books if b.spread[fav_team][0] == line_pt]
        if len(same) >= 2:
            cheap = max(same, key=lambda b: b.spread[fav_team][1])
            dear = min(same, key=lambda b: b.spread[fav_team][1])
            if cheap.spread[fav_team][1] - dear.spread[fav_team][1] >= 0.03:
                tail = (" — a sharp book charging less on the favorite can mean it expects a more "
                        f"balanced game or is taking {dog_team} money." if cheap.tier == "sharp"
                        else " — line-shop it.")
                sp_ins.append(f"cheapest {fav_team} {_pt(line_pt)} at {cheap.title} "
                              f"({american(cheap.spread[fav_team][1])}) vs "
                              f"{american(dear.spread[fav_team][1])} at {dear.title}{tail}")
        sigma = SPREAD_SIGMA.get(sport_key)
        if sigma and fav_team in consensus:
            implied = _phi(margin / sigma)
            ml_p = consensus[fav_team]
            diff = implied - ml_p
            if diff >= DISCREPANCY:
                conf -= 3
                reasons.append("spread and moneyline disagree (−3)")
                sp_ins.append(f"large spread ({_pt(line_pt)}) but the ML only gives {fav_team} "
                              f"{_pct(ml_p)} (a {margin:g}-pt spread implies ~{_pct(implied)}) — the "
                              f"game may be closer than the spread says; value on {dog_team} "
                              f"{_pt(-line_pt)}.")
                angles.append((4, f"{fav_team} wins outright, but {dog_team} covers {_pt(-line_pt)}."))
                sp_outlook += f" {dog_team} may keep it within the spread."
            elif diff <= -DISCREPANCY:
                sp_ins.append(f"the ML ({_pct(ml_p)}) is stronger than a {margin:g}-pt spread implies "
                              f"(~{_pct(implied)}) — market trusts {fav_team} to win more than to "
                              "win big.")
                angles.append((3, f"{fav_team} ML over {fav_team} {_pt(line_pt)} — win likely, "
                                  "margin less certain."))
            elif margin / sigma >= 0.6:
                sp_outlook += " a dominant performance is priced in."
        base_sp = ((baseline or {}).get("spread") or {}).get("books") or {}
        olds = [v.get(fav_team) for v in base_sp.values() if v.get(fav_team) is not None]
        if olds:
            old_pt = statistics.median(olds)
            if abs(old_pt - line_pt) >= 0.5:
                toward = abs(line_pt) > abs(old_pt)
                sp_ins.append(f"spread moved {_pt(old_pt)} → {_pt(line_pt)} on {fav_team} — likely "
                              + ("money (or news) backing the favorite." if toward
                                 else f"money on {dog_team} or news hurting {fav_team}."))
    else:
        sp_ins.append("no point spread in the feed for this game — skipped.")

    # ── total ──
    tot_ins: list[str] = []
    tot_books = [b for b in books if b.total]
    if tot_books:
        points = [b.total[0] for b in tot_books]
        tline = statistics.median(points)
        rng = f"{min(points):g}–{max(points):g}" if min(points) != max(points) else f"{tline:g} everywhere"
        at_line = [b for b in tot_books if b.total[0] == tline]
        over = _mean([b.total[1] for b in at_line])
        under = _mean([b.total[2] for b in at_line])
        lean = ""
        if under - over >= 0.04:
            lean = "over"
        elif over - under >= 0.04:
            lean = "under"
        if lean:
            tot_ins.append(f"books are shading the {lean} at {tline:g} (over {american(over)} / under "
                           f"{american(under)}) — likely money on the {lean}.")
            angles.append((1, f"lean {lean} {tline:g} — books are charging more on that side."))
        tot_ins.insert(0, f"market total {tline:g} (range {rng}) — that's the scoring environment "
                          "the books expect.")
        base_tot = ((baseline or {}).get("total") or {}).get("books") or {}
        if base_tot:
            old = statistics.median(list(base_tot.values()))
            if abs(old - tline) >= 0.5:
                tot_ins.append(f"total moved {old:g} → {tline:g} — likely "
                               + ("weather, pace or injury news, or money on the over."
                                  if tline > old else "weather, injury news, or money on the under."))
    else:
        tot_ins.append("no total in the feed for this game — skipped.")

    reasons.append("aureon's fundamentals model not connected — confidence is market-only")
    conf = max(1.0, min(99.0, conf))
    angles.sort(key=lambda a: -a[0])
    angle = angles[0][1] if angles else (f"{winner} ML at the consensus price — no sharp edge beyond "
                                         "the market; small stake or pass.")

    return AvaReport(
        event_id=event.get("id", ""), sport_key=sport_key,
        sport=event.get("sport_title") or sport_key, home=home, away=away, commence=commence,
        books=books, winner=winner, loser=loser, win_prob=p, best_price=best_price,
        best_book=best_book, ev=ev, confidence=conf, confidence_reasons=reasons,
        ml_insights=ml_ins, ml_outlook=ml_outlook, spread_insights=sp_ins,
        spread_outlook=sp_outlook.strip(), total_insights=tot_ins, sharp_angle=angle,
        not_connected=[
            "public-vs-sharp betting splits (Action Network, VSiN) — no licensed feed",
            "pre-game intel: injuries, rest/travel, weather, team efficiency (DVOA/Net Rating)",
            "aureon's derived win probability & projected total — not computed, never guessed",
        ],
        baseline_time=(base_ml.get("ts", "") if base_ml else ""))


def _best(books: list[BookLine], team: str) -> tuple[float, str]:
    priced = [(b.ml[team], b.title) for b in books if team in b.ml]
    return max(priced) if priced else (0.0, "")


def _spread_favorite(books: list[BookLine]) -> str:
    votes: dict[str, int] = {}
    for b in books:
        fav = min(b.spread, key=lambda t: b.spread[t][0])
        votes[fav] = votes.get(fav, 0) + 1
    return max(votes, key=votes.get)


# ── rendering (plain text blocks for an embed) ───────────────────────────
def render_sections(r: AvaReport) -> dict[str, str]:
    shown = r.books[:MAX_BOOKS_SHOWN]
    ml_lines = [f"- {b.title} *({b.tier})*: {r.away} {american(b.ml[r.away])}, "
                f"{r.home} {american(b.ml[r.home])}" for b in shown if b.ml]
    sp_lines = []
    for b in shown:
        if b.spread:
            fav = min(b.spread, key=lambda t: b.spread[t][0])
            pt, price = b.spread[fav]
            sp_lines.append(f"- {b.title}: {fav} {_pt(pt)} ({american(price)})")
    tot_lines = [f"- {b.title}: {b.total[0]:g} (o {american(b.total[1])} / u {american(b.total[2])})"
                 for b in shown if b.total]
    extra = len(r.books) - len(shown)
    more = [f"- …and {extra} more book(s)"] if extra > 0 else []

    def block(lines: list[str], insights: list[str], outlook: str = "") -> str:
        body = lines + more + [f"→ {i}" for i in insights]
        if outlook:
            body.append(f"→ {outlook}")
        return "\n".join(body)

    return {
        "moneyline": block(ml_lines, r.ml_insights, r.ml_outlook),
        "spread": block(sp_lines, r.spread_insights, r.spread_outlook) if sp_lines else
                  "\n".join(f"→ {i}" for i in r.spread_insights),
        "total": block(tot_lines, r.total_insights) if tot_lines else
                 "\n".join(f"→ {i}" for i in r.total_insights),
    }
