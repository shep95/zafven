# Ava Sports-Betting — methodology contract

Source: "Ava Sports-Betting" spec (supplied by Asher). Runs daily at 12:00 PM Eastern
on the day's best game from whichever major sport is in season. Ava's mind is Mistral
running the aureon skill (`core/ava_mind.py`), reasoning over today's real slate from
ESPN's public scoreboard (`core/espn.py`) — one book's lines incl. where they opened,
plus team records. With an Odds API key the multi-book engine (`core/ava.py`) is used
instead. Posting: `cogs/sports_cog.py` (daily post + `/sportspick`). This file is the
reference for what Ava does and what it deliberately does not do.

## objective
Analyze one game's betting odds like a professional (sharp) bettor: predict the
outright winner, give a confidence level, and identify any "sharp angle" — value or
an unexpected game dynamic — by comparing subtle differences across sportsbooks.

## required inputs (per game, at least two books, retail + sharp where possible)
- moneyline (ML) odds for both teams
- point spread + juice for both teams
- total (over/under) line + juice

## sources
1. retail books (public sentiment, volume): DraftKings, FanDuel, BetMGM, Caesars, ESPN BET
2. sharp / high-limit books (true price): Circa Sports, Bet365 — plus Pinnacle,
   BetOnline/LowVig and exchanges where the feed has them
3. aggregators (consensus, public-vs-sharp splits): Action Network, FOX Sports,
   CBS Sports, VSiN — **not connected** (no licensed feed); never cited or invented

## moneyline analysis
- cross-book comparison of both teams' ML
- confidence trend: favorite's ML getting more negative (e.g. -425 → -430) = rising
  market confidence; underdog shrinking (+320 → +310) = growing sharp interest
- sharper price: a more negative favorite ML at sharp books than retail = professional
  consensus on that team
- implied win probability per book (de-vigged) to quantify sentiment and gaps

## spread analysis
- expected margin from the spread
- spread vs ML discrepancy: big spread but ML not proportionally strong → game may
  be closer than the spread; value on the underdog covering
- "cheaper" spread: lower juice on the favorite at a sharp book (e.g. -10.5 at -110 vs
  -115) can mean that book expects a more balanced game
- public vs sharp spread action (aggregator splits) — not connected

## total analysis
- scoring environment from the O/U line
- movement in the total (conditions, injuries, betting shifts)

## synthesis & output
GAME: [team A] vs [team B]
moneyline comparison (per book) → key insight → outright likelihood
spread (per book) → key insight → decisiveness
total (per book) → key insight
WINNER PREDICTION · CONFIDENCE · SHARP ANGLE

## modifications
- **pre-game intelligence** (records, ATS/O-U, injuries, rest, travel, weather, DVOA /
  Net Rating) and **aureon's derived win probability & projected total** come from
  fundamentals only. no fundamentals feed is connected, so these are reported as not
  computed — never guessed.
- **root-cause logic:** every insight names its most probable underlying mechanism
  ("likely sharp action", "likely public money", "likely stale line", "likely injury
  or weather news"), worded as an inference, not a fact.
- **numeric confidence:** a 0–100% score with its reasons. Ava's score starts from the
  market's no-vig win chance and is adjusted for book agreement, sharp-vs-retail
  alignment, line movement and spread/ML consistency. it is an agreement-weighted
  score, not a calibrated probability, and the post says so.
- **explicit citation:** any aggregator figure must be quoted with its source; since
  none is connected, none is shown.
