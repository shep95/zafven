"""Ava's mind — Mistral, running the Aureon skill and the Ava method, reads today's
real slate and makes the call. No odds-API key needed.

Flow: ESPN gives the real games and lines (core/espn.py) → this module hands them to
Mistral with the Aureon contract + Ava methodology (brains/aureon.md,
brains/ava_sports.md) → Mistral picks the sport/game of the day and returns a
structured read (winner, confidence, Aureon's own win probability, insights, sharp
angle) → we validate it against the real data before anything is posted.

Evidence integrity: the model may only reason over the numbers it was given. The
odds shown in the post are rendered from ESPN's data, never from model text, and a
reply that names a game or team not on the slate is rejected.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from core import espn
from core.brain_loader import load
from core.model_gateway import GatewayError

MAX_SLATE = 24
_LEAGUE_ORDER = {key: i for i, (key, _p, _n) in enumerate(espn.MAJOR_LEAGUES)}

_RULES = """
you are Ava, zafven's sports-betting analyst. you run on the aureon contract above and
the ava methodology above. you are reading REAL data supplied below — today's games
with their real lines from one sportsbook, team records, and where the line opened.

hard rules:
- use ONLY the numbers and facts in the slate. never invent odds, injuries, lineups,
  news, weather, trends, or betting splits. if something isn't in the slate, it's unknown.
- one book only: say so instead of pretending to compare books.
- every insight names its most probable underlying mechanism, worded as an inference
  ("likely sharp money", "likely public overreaction"), never as fact.
- aureon_win_prob is YOUR independent estimate for the predicted winner from the
  fundamentals in the slate only (records, home/road splits, home advantage) — NOT
  from the moneyline. compare it to the market's number in your confidence reason.
- confidence is a 1-99 score with a concise explanation of what drives it.
- write in zafven's lowercase voice (capitalize team and league names).
- reply with ONE json object and nothing else.
""".strip()

_SCHEMA = """
json keys:
{
  "game_id": "<id in [brackets] from the slate>",
  "sport_reason": "<why this is the game/sport of the day — one sentence>",
  "winner": "<exact team name from that game>",
  "confidence": <integer 1-99>,
  "confidence_reason": "<factors behind the confidence>",
  "aureon_win_prob": <integer 1-99, your fundamentals-only estimate for the winner>,
  "projected_total": <number, or null if you can't project one from the slate>,
  "moneyline_insight": "<key moneyline read + likely mechanism>",
  "spread_insight": "<key spread read + likely mechanism, or 'no spread posted'>",
  "total_insight": "<key total read + likely mechanism, or 'no total posted'>",
  "sharp_angle": "<one concise, actionable angle>"
}
""".strip()


@dataclass
class AvaRead:
    game: espn.Game
    winner: str
    loser: str
    market_prob: float | None      # no-vig win chance from the real moneyline (computed here)
    confidence: int
    confidence_reason: str
    aureon_prob: int | None
    projected_total: float | None
    sport_reason: str
    ml_insight: str
    spread_insight: str
    total_insight: str
    sharp_angle: str


def build_slate(games: list[espn.Game]) -> list[espn.Game]:
    """Games with odds, interleaved across leagues so every major sport gets a look."""
    with_odds = [g for g in games if g.has_odds]
    by_league: dict[str, list[espn.Game]] = {}
    for g in sorted(with_odds, key=lambda g: g.start):
        by_league.setdefault(g.league, []).append(g)
    order = sorted(by_league, key=lambda k: _LEAGUE_ORDER.get(k, 99))
    slate: list[espn.Game] = []
    while len(slate) < MAX_SLATE and any(by_league[k] for k in order):
        for k in order:
            if by_league[k] and len(slate) < MAX_SLATE:
                slate.append(by_league[k].pop(0))
    return slate


def _implied(ml: int) -> float:
    return 100 / (ml + 100) if ml > 0 else -ml / (-ml + 100)


def market_prob(game: espn.Game, team: str) -> float | None:
    h, a = game.home.ml_now, game.away.ml_now
    if h is None or a is None:
        return None
    ph, pa = _implied(h), _implied(a)
    total = ph + pa
    if total <= 0:
        return None
    return (ph if team == game.home.name else pa) / total


def _json_object(text: str) -> dict:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no json object in the reply")
    return json.loads(text[start:end + 1])


def _match_team(name: str, game: espn.Game) -> str | None:
    """The side the model named. Exact name/abbreviation first; a partial match only
    counts when it fits exactly one side (two 'Los Angeles' teams must not collide)."""
    n = (name or "").strip().lower()
    if not n:
        return None
    sides = (game.home, game.away)
    for side in sides:
        if n == side.name.lower() or (side.abbr and n == side.abbr.lower()):
            return side.name
    partial = [s for s in sides if n in s.name.lower() or s.name.lower() in n]
    return partial[0].name if len(partial) == 1 else None


def _clamp_int(value, lo: int, hi: int) -> int | None:
    try:
        return max(lo, min(hi, int(round(float(value)))))
    except (TypeError, ValueError):
        return None


def validate(data: dict, slate: list[espn.Game]) -> AvaRead:
    game = next((g for g in slate if g.id == str(data.get("game_id", "")).strip("[] ")), None)
    if game is None:
        raise ValueError("the model picked a game that isn't on today's slate")
    winner = _match_team(str(data.get("winner", "")), game)
    if winner is None:
        raise ValueError("the model named a winner who isn't in that game")
    loser = game.away.name if winner == game.home.name else game.home.name
    conf = _clamp_int(data.get("confidence"), 1, 99)
    if conf is None:
        raise ValueError("the model gave no numeric confidence")
    total = data.get("projected_total")
    try:
        total = float(total) if total is not None else None
    except (TypeError, ValueError):
        total = None

    def txt(key: str, fallback: str = "") -> str:
        return " ".join(str(data.get(key) or fallback).split())[:600]

    return AvaRead(
        game=game, winner=winner, loser=loser, market_prob=market_prob(game, winner),
        confidence=conf, confidence_reason=txt("confidence_reason"),
        aureon_prob=_clamp_int(data.get("aureon_win_prob"), 1, 99), projected_total=total,
        sport_reason=txt("sport_reason"), ml_insight=txt("moneyline_insight"),
        spread_insight=txt("spread_insight", "no spread posted"),
        total_insight=txt("total_insight", "no total posted"), sharp_angle=txt("sharp_angle"))


async def read_slate(gateway, games: list[espn.Game], focus: espn.Game | None = None) -> AvaRead:
    """Ask Ava (Mistral + Aureon) for today's read. `focus` forces one game."""
    slate = [focus] if focus is not None else build_slate(games)
    if not slate:
        raise GatewayError("no games with posted lines on today's slate.")
    system = f"{load('aureon')}\n\n{load('ava_sports')}\n\n{_RULES}"
    ask = ("analyze this game." if focus is not None else
           "pick the single game of the day — the one where you have the clearest, best-supported "
           "read — and analyze it. its league is the sport of the day.")
    prompt = (f"{ask}\n\nTODAY'S SLATE (real data):\n\n"
              + "\n\n".join(espn.describe(g) for g in slate)
              + f"\n\n{_SCHEMA}")
    last_error = ""
    for _attempt in range(2):
        raw = await gateway.narrate(system, prompt if not last_error else
                                    f"{prompt}\n\nyour last reply was rejected: {last_error}. "
                                    "reply with valid json that follows the rules.",
                                    web_search=False, max_tokens=900, temperature=0.4,
                                    use_learned_patterns=False)
        try:
            return validate(_json_object(raw), slate)
        except (ValueError, json.JSONDecodeError) as exc:
            last_error = str(exc)
    raise GatewayError(f"ava couldn't produce a valid read ({last_error}).")
