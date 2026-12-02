"""Central configuration for zafven, loaded from environment / .env."""
from __future__ import annotations

import os
from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _csv(name: str, default: str) -> list[str]:
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


# ── Discord ──────────────────────────────────────────────────────────────
TOKEN: str = os.getenv("DISCORD_TOKEN", "").strip()
VOICE_BOT_TOKENS: list[str] = _csv("VOICE_BOT_TOKENS", "")
GUILD_ID: int | None = _int("GUILD_ID", 0) or None     # a typo'd id must not crash startup
# The bot's creator/owner. Has owner-only controls (see cogs/owner_cog.py) and is
# always exempt from the bot's own auto-moderation. Defaults to Asher's account.
OWNER_ID: int = _int("OWNER_ID", 909200076637872188)
PUBLIC_BOT_MODE: bool = os.getenv("PUBLIC_BOT_MODE", "true").strip().lower() in {"1", "true", "yes"}
HOUSEOFASHER_INVITE_URL: str = "https://discord.gg/M9hnebRwvk"
HOUSEOFASHER_GUILD_ID: int = _int("HOUSEOFASHER_GUILD_ID", 0)
ASHER_USER_ID: int = _int("ASHER_USER_ID", 909200076637872188)
ASHER_MAX_SAMPLES: int = _int("ASHER_MAX_SAMPLES", 200)
ASHER_SCAN_PER_CHANNEL: int = _int("ASHER_SCAN_PER_CHANNEL", 500)
MEMBER_LOG_CHANNEL: str = os.getenv("MEMBER_LOG_CHANNEL", "member-log").strip()
WELCOME_CHANNEL: str = os.getenv("WELCOME_CHANNEL", "welcome").strip()
DELETED_LOG_CHANNEL: str = os.getenv("DELETED_LOG_CHANNEL", "message-log").strip()
MESSAGE_LOG_ENABLED: bool = os.getenv("MESSAGE_LOG_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
PROTECTED_ROLES: list[str] = [r.lower() for r in _csv("PROTECTED_ROLES", "Admin,Moderator,Mod,Booster")]
DEFAULT_INACTIVE_DAYS: int = _int("DEFAULT_INACTIVE_DAYS", 30)
ACTIVITY_SCAN_LIMIT: int = _int("ACTIVITY_SCAN_LIMIT", 2000)
JOIN_GRACE_DAYS: int = _int("JOIN_GRACE_DAYS", 7)

# ── Mistral LLM (required) ───────────────────────────────────────────────
# Zafven's brain runs on Mistral (https://console.mistral.ai). OpenAI-compatible
# chat/completions API. Note: Mistral has no text-to-speech, so spoken-voice
# features are off until a dedicated TTS provider is wired in (see voice_cog).
MISTRAL_API_KEY: str = os.getenv("MISTRAL_API_KEY", "").strip()
MISTRAL_BASE_URL: str = os.getenv("MISTRAL_BASE_URL", "https://api.mistral.ai/v1").strip().rstrip("/")
# Main (heavier) model for readings/research/synthesis.
MISTRAL_MODEL: str = os.getenv("MISTRAL_MODEL", "mistral-large-latest").strip()
# Vision-capable model used automatically when an image is supplied (Pixtral family).
MISTRAL_VISION_MODEL: str = os.getenv("MISTRAL_VISION_MODEL", "pixtral-large-latest").strip()
# Live chat uses its own (optionally lighter/faster) model for snappy banter.
CHAT_MODEL: str = os.getenv("CHAT_MODEL", "").strip() or os.getenv("MISTRAL_CHAT_MODEL", "mistral-small-latest").strip()
MISTRAL_MAX_TOKENS: int = _int("MISTRAL_MAX_TOKENS", 1200)
MISTRAL_TIMEOUT: int = _int("MISTRAL_TIMEOUT", 45)
# Prepend uncensored truth directive to every LLM system prompt (except explicit opt-outs).
UNCENSORED_MODE: bool = os.getenv("UNCENSORED_MODE", "true").strip().lower() in {"1", "true", "yes"}

# ── Chat-triggered member readings ──────────────────────────────────────
# Members with any of these roles are exempt and cannot be profiled.
PROFILE_OPTOUT_ROLES: list[str] = [r.lower() for r in _csv("PROFILE_OPTOUT_ROLES", "no-readings")]

# ── Manual member reports ────────────────────────────────────────────────
MOD_ALERT_CHANNEL: str = os.getenv("MOD_ALERT_CHANNEL", "mod-alerts").strip()
MOD_ROLES: list[str] = _csv("MOD_ROLES", "Moderator,Admin,Mod")

# ── Verbal-entrapment watch (/rerunintel + 24/7 passive mod alerts) ──────
# Detects messages that try to trap people with words (admission-baiting, info/
# incrimination fishing, false confidentiality, coercion). Flags the TACTIC with a
# confidence estimate — never a person's identity. Passive watch alerts mods
# privately; off by default. /rerunintel works regardless (mods only).
INTEL_WATCH_ENABLED: bool = os.getenv("INTEL_WATCH_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
try:
    INTEL_ALERT_THRESHOLD: float = float(os.getenv("INTEL_ALERT_THRESHOLD", "0.68") or 0.68)
except ValueError:
    INTEL_ALERT_THRESHOLD = 0.68

# ── Music player (YouTube → voice channel) ───────────────────────────────
MUSIC_ENABLED: bool = os.getenv("MUSIC_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Max tracks a single guild can have queued at once.
MUSIC_MAX_QUEUE: int = _int("MUSIC_MAX_QUEUE", 100)
# Optional path to a cookies.txt export — lets yt-dlp past YouTube's "sign in to
# confirm you're not a bot" checks that hit datacenter IPs (e.g. on Railway).
MUSIC_COOKIE_FILE: str = os.getenv("MUSIC_COOKIE_FILE", "").strip()
# Easier on hosts with no filesystem: paste the whole cookies.txt CONTENT here and
# it's written to a temp file at runtime. MUSIC_COOKIE_FILE takes precedence.
MUSIC_COOKIES: str = os.getenv("MUSIC_COOKIES", "")
# Optional proxy URL (e.g. http://user:pass@host:port) for yt-dlp — routing
# through a residential proxy also gets past YouTube's datacenter bot check.
MUSIC_PROXY: str = os.getenv("MUSIC_PROXY", "").strip()
# Fall back to SoundCloud for searches and YouTube links with a retrievable title.
MUSIC_SOUNDCLOUD_FALLBACK: bool = os.getenv("MUSIC_SOUNDCLOUD_FALLBACK", "true").strip().lower() in {"1", "true", "yes"}
# Allow the persistent 24/7 mode (/247) that keeps the bot in the VC and rejoins
# after a restart or disconnect. Set false to forbid it.
MUSIC_247_ALLOWED: bool = os.getenv("MUSIC_247_ALLOWED", "true").strip().lower() in {"1", "true", "yes"}
# FFmpeg audio filter chain for Discord output. The default resamples cleanly to
# Discord's 48 kHz stereo target and limits peaks that can buzz on phone speakers.
MUSIC_AUDIO_FILTER: str = os.getenv(
    "MUSIC_AUDIO_FILTER",
    "aresample=48000:resampler=soxr:precision=28,alimiter=limit=0.95"
).strip()

# Bible reference replies
BIBLE_REPLY_ENABLED: bool = os.getenv("BIBLE_REPLY_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
BIBLE_TRANSLATIONS: list[str] = _csv("BIBLE_TRANSLATIONS", "kjv,web,asv,dra")
BIBLE_MAX_TRANSLATIONS: int = _int("BIBLE_MAX_TRANSLATIONS", 4)
BIBLE_MAX_REFERENCES: int = _int("BIBLE_MAX_REFERENCES", 2)
BIBLE_TIMEOUT_SECONDS: int = _int("BIBLE_TIMEOUT_SECONDS", 8)


# ── Culture adaptation (learn the server's vibe) ─────────────────────────
CULTURE_ADAPT_ENABLED: bool = os.getenv("CULTURE_ADAPT_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
CULTURE_REFRESH_HOURS: int = _int("CULTURE_REFRESH_HOURS", 12)

# ── Live chat personality (Zafven) ───────────────────────────────────────
CHAT_ENABLED: bool = os.getenv("CHAT_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Chance (0.0-1.0) she chimes in on a message that didn't address her. 0 = only
# replies when @mentioned or replied to.
CHAT_AMBIENT_CHANCE: float = float(os.getenv("CHAT_AMBIENT_CHANCE", "0.0") or 0.0)
CHAT_COOLDOWN_SECONDS: int = _int("CHAT_COOLDOWN_SECONDS", 6)
CHAT_CONTEXT_MESSAGES: int = _int("CHAT_CONTEXT_MESSAGES", 12)
# Restrict chatting to these channel names (comma-separated). Empty = everywhere.
CHAT_CHANNELS: list[str] = _csv("CHAT_CHANNELS", "")
# Addressed chat can scan other readable channels for short source snippets and
# quote who said them when answering questions about server context.
CHAT_CROSS_CHANNEL_SOURCES: bool = os.getenv("CHAT_CROSS_CHANNEL_SOURCES", "true").strip().lower() in {"1", "true", "yes"}
CHAT_SOURCE_CHANNELS: int = _int("CHAT_SOURCE_CHANNELS", 8)
CHAT_SOURCE_MESSAGES_PER_CHANNEL: int = _int("CHAT_SOURCE_MESSAGES_PER_CHANNEL", 30)
CHAT_SOURCE_SNIPPETS: int = _int("CHAT_SOURCE_SNIPPETS", 6)

# ── Voice (text-to-speech) ───────────────────────────────────────────────
# Mistral has no TTS, so spoken-voice output is disabled until a dedicated TTS
# provider is configured. These are placeholders for that future integration.
TTS_ENABLED: bool = os.getenv("TTS_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
TTS_PROVIDER: str = os.getenv("TTS_PROVIDER", "").strip()
TTS_API_KEY: str = os.getenv("TTS_API_KEY", "").strip()
TTS_VOICE: str = os.getenv("TTS_VOICE", "").strip()

# ── YouTube + knowledge reports ──────────────────────────────────────────
# Optional YouTube Data API v3 key for /youtube search (real video links).
YOUTUBE_API_KEY: str = os.getenv("YOUTUBE_API_KEY", "").strip()
# Public channel where /learn posts knowledge / intelligence reports.
KNOWLEDGE_CHANNEL: str = os.getenv("KNOWLEDGE_CHANNEL", "knowledge").strip()

# ── Phase 2: persistence + scheduled/stateful features ───────────────────
DATA_CHANNEL: str = os.getenv("DATA_CHANNEL", "zafven-data").strip()
BOT_DATA_DIR: str = os.getenv("BOT_DATA_DIR", "./zafven-storage").strip()
MESSAGE_BACKUP_ENABLED: bool = os.getenv("MESSAGE_BACKUP_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
MESSAGE_BACKUP_CATEGORY: str = os.getenv("MESSAGE_BACKUP_CATEGORY", "message-backups").strip()
USER_MEMORY_CATEGORY: str = os.getenv("USER_MEMORY_CATEGORY", "zafven-memory").strip()

# Initiation ranks (activity XP -> roles)
RANKS_ENABLED: bool = os.getenv("RANKS_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
RANK_COOLDOWN_SECONDS: int = _int("RANK_COOLDOWN_SECONDS", 60)
# Role ladder as "RoleName:level" pairs; level = floor(sqrt(xp/100)).
RANK_LADDER: list[str] = _csv("RANK_LADDER", "Helper:1,Regular:3,Trusted:6,Steward:10,Elder:15")

# ── Welcome DMs + invite tracking / referral leaderboard ─────────────────
INVITES_ENABLED: bool = os.getenv("INVITES_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
WELCOME_DM_ENABLED: bool = os.getenv("WELCOME_DM_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Optional invitation override; blank uses the supplied Houseofasher relaunch text.
# Supports {invite_link}, otherwise the link is appended.
WELCOME_DM_MESSAGE: str = os.getenv("WELCOME_DM_MESSAGE", "").strip()
# Channel where "X invited Y" join credits are posted. Blank = don't announce.
INVITE_LOG_CHANNEL: str = os.getenv("INVITE_LOG_CHANNEL", "invite-log").strip()


# ── Acoustic observation platform (/listen) ──────────────────────────────
# Deterministic control/storage/search/audit layer for authorized audio sessions.
# The bot cannot read your mic — capture needs a separate client, and transcription
# needs an external engine (off by default → sessions produce no transcripts).
LISTEN_ENABLED: bool = os.getenv("LISTEN_ENABLED", "true").strip().lower() in {"1", "true", "yes"}

# Seconds to wait after startup before rejoining saved 24/7 voice channels. During a
# deploy the old and new containers overlap for ~15 s and both are the same Discord
# user; rejoining at once makes them kick each other out of voice (close code 4006).
MUSIC_RESTORE_DELAY: int = _int("MUSIC_RESTORE_DELAY", 25)

# ── Quote press (quote-card rendering under load) ────────────────────────
# Worker processes that draw quote cards in parallel. -1 = one per CPU core (default),
# 0 = threads only. Requests past QUOTE_MAX_QUEUE waiting get a polite "busy" reply;
# a render taking longer than QUOTE_TIMEOUT seconds fails cleanly instead of hanging.
QUOTE_WORKERS: int = _int("QUOTE_WORKERS", -1)
QUOTE_MAX_QUEUE: int = _int("QUOTE_MAX_QUEUE", 2000)
QUOTE_TIMEOUT: int = _int("QUOTE_TIMEOUT", 90)

# ── Ava sports-betting (daily game read) ─────────────────────────────────
# Ava runs on Mistral (the aureon skill): she reads today's real slate from ESPN's
# public scoreboard (no key) and makes the call. Every day at SPORTS_PICK_TIME in
# SPORTS_PICK_TZ (default 12:00 PM Eastern, daylight-saving aware) she picks the
# sport/game of the day across the major leagues and posts one read per server to
# SPORTS_PICKS_CHANNEL (falls back to any channel with "bet" in its name).
# ODDS_API_KEY is OPTIONAL — set it to switch to the multi-book comparison engine.
ODDS_API_KEY: str = os.getenv("ODDS_API_KEY", "").strip()
SPORTS_PICKS_ENABLED: bool = os.getenv("SPORTS_PICKS_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
SPORTS_PICKS_CHANNEL: str = os.getenv("SPORTS_PICKS_CHANNEL", "sports-betting").strip()
SPORTS_PICK_TIME: str = os.getenv("SPORTS_PICK_TIME", "12:00").strip()
SPORTS_PICK_TZ: str = os.getenv("SPORTS_PICK_TZ", "America/New_York").strip()
# Don't post a missed pick after this local hour (e.g. bot was down all afternoon).
SPORTS_PICK_LATEST_HOUR: int = _int("SPORTS_PICK_LATEST_HOUR", 20)
SPORTS_PICK_REGION: str = os.getenv("SPORTS_PICK_REGION", "us").strip()
# Major sports Ava chooses from. Only the ones in season today are scanned (the
# in-season check costs no API credits).
SPORTS_PICK_SPORTS: list[str] = _csv(
    "SPORTS_PICK_SPORTS",
    "americanfootball_nfl,basketball_nba,baseball_mlb,icehockey_nhl,"
    "americanfootball_ncaaf,basketball_ncaab,basketball_wnba,soccer_epl,"
    "soccer_uefa_champs_league,soccer_usa_mls,mma_mixed_martial_arts")

# ── /import social mirroring (owner only) ────────────────────────────────
# X/Twitter needs a paid-tier X API bearer token to read timelines; Bluesky,
# Mastodon, RSS work without keys; YouTube full history uses YOUTUBE_API_KEY.
X_BEARER_TOKEN: str = os.getenv("X_BEARER_TOKEN", "").strip()
IMPORT_POLL_MINUTES: int = _int("IMPORT_POLL_MINUTES", 10)
IMPORT_MAX_HISTORY: int = _int("IMPORT_MAX_HISTORY", 2000)

# ── Personal safety companion (check-ins + SOS; no recording) ────────────
SAFETY_ENABLED: bool = os.getenv("SAFETY_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Optional channel name where SOS/overdue alerts are ALSO posted (blank = DM only).
SAFETY_ALERT_CHANNEL: str = os.getenv("SAFETY_ALERT_CHANNEL", "").strip()
# Add an honest note about /safety to the new-member welcome DM.
SAFETY_IN_WELCOME_DM: bool = os.getenv("SAFETY_IN_WELCOME_DM", "true").strip().lower() in {"1", "true", "yes"}

# ── Asherin adaptive intelligence layer ──────────────────────────────────
# Master switch for the scoped-memory + pattern-intelligence + learning layer.
INTELLIGENCE_ENABLED: bool = os.getenv("INTELLIGENCE_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Whether persistent USER memory is ON by default (each user can still /memory off).
MEMORY_USER_DEFAULT_ON: bool = os.getenv("MEMORY_USER_DEFAULT_ON", "true").strip().lower() in {"1", "true", "yes"}
# Whether per-server (PROJECT) memory is ON by default.
MEMORY_PROJECT_DEFAULT_ON: bool = os.getenv("MEMORY_PROJECT_DEFAULT_ON", "true").strip().lower() in {"1", "true", "yes"}
# Max durable memory items kept per user / per server.
MEMORY_USER_MAX: int = _int("MEMORY_USER_MAX", 40)
MEMORY_PROJECT_MAX: int = _int("MEMORY_PROJECT_MAX", 200)
# Let a server point zafven at its OWN model API key (stored per guild, never put
# in prompts/patterns/memory/logs). OFF by default: storing third-party keys in
# Discord-backed storage is opt-in and not KMS-grade encryption.
PROVIDER_USER_KEYS_ENABLED: bool = os.getenv("PROVIDER_USER_KEYS_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
# Global (cross-guild) pattern learning. The abstracted, privacy-filtered monthly
# pipeline that promotes reusable mechanisms — never raw user/project data.
GLOBAL_LEARNING_ENABLED: bool = os.getenv("GLOBAL_LEARNING_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Which guild's store hosts the global pattern registry (0 = use GUILD_ID, else the
# first guild the bot is in). Set this to a control server you own for stability.
GLOBAL_DATA_GUILD: int = _int("GLOBAL_DATA_GUILD", 0)
# Run the monthly global-learning cycle automatically (a scheduled task loop).
GLOBAL_LEARNING_AUTORUN: bool = os.getenv("GLOBAL_LEARNING_AUTORUN", "true").strip().lower() in {"1", "true", "yes"}


def validate() -> list[str]:
    """Return a list of fatal config problems (empty == OK)."""
    problems = []
    if not TOKEN:
        problems.append("DISCORD_TOKEN is not set.")
    if len(set([TOKEN, *VOICE_BOT_TOKENS])) != len([TOKEN, *VOICE_BOT_TOKENS]):
        problems.append("Use distinct bot accounts/tokens for VOICE_BOT_TOKENS; do not repeat DISCORD_TOKEN.")
    return problems


def warnings() -> list[str]:
    """Non-fatal gaps: the bot still starts, but some features stay off."""
    notes = []
    if not MISTRAL_API_KEY:
        notes.append("MISTRAL_API_KEY is not set — AI chat, readings and writing features will "
                     "answer that the brain is offline. Music, quotes, sports picks, search, "
                     "owner tools and logging still work.")
    return notes
