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
GUILD_ID: int | None = int(os.getenv("GUILD_ID")) if os.getenv("GUILD_ID", "").strip() else None
# The bot's creator/owner. Has owner-only controls (see cogs/owner_cog.py) and is
# always exempt from the bot's own auto-moderation. Defaults to Asher's account.
OWNER_ID: int = _int("OWNER_ID", 909200076637872188)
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

# ── /profile (communication-style read of a member) ──────────────────────
# Members with any of these roles are exempt and cannot be profiled.
PROFILE_OPTOUT_ROLES: list[str] = [r.lower() for r in _csv("PROFILE_OPTOUT_ROLES", "no-readings")]

# ── Anti-spam / anti-scam ────────────────────────────────────────────────
ANTISPAM_ENABLED: bool = os.getenv("ANTISPAM_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Flood: more than N messages within this many seconds = spam.
ANTISPAM_FLOOD_COUNT: int = _int("ANTISPAM_FLOOD_COUNT", 5)
ANTISPAM_FLOOD_SECONDS: int = _int("ANTISPAM_FLOOD_SECONDS", 7)
# Same message repeated this many times = spam.
ANTISPAM_DUPLICATE_COUNT: int = _int("ANTISPAM_DUPLICATE_COUNT", 3)
# More than this many @mentions in one message = spam.
ANTISPAM_MAX_MENTIONS: int = _int("ANTISPAM_MAX_MENTIONS", 5)
# Delete Discord invite links posted by non-mods.
ANTISPAM_BLOCK_INVITES: bool = os.getenv("ANTISPAM_BLOCK_INVITES", "true").strip().lower() in {"1", "true", "yes"}
# Timeout (mute) duration applied to spammers, in seconds (0 = don't timeout).
ANTISPAM_TIMEOUT_SECONDS: int = _int("ANTISPAM_TIMEOUT_SECONDS", 300)
ANTISPAM_BYPASS_MODS: bool = os.getenv("ANTISPAM_BYPASS_MODS", "true").strip().lower() in {"1", "true", "yes"}

# ── File / image safety scanning ─────────────────────────────────────────
FILESCAN_ENABLED: bool = os.getenv("FILESCAN_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
# NSFW image classification via Gemini vision (costs an API call per image).
NSFW_SCAN_ENABLED: bool = os.getenv("NSFW_SCAN_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
# Don't remove NSFW images in Discord age-gated (NSFW) channels.
NSFW_ALLOW_IN_NSFW_CHANNELS: bool = os.getenv("NSFW_ALLOW_IN_NSFW_CHANNELS", "true").strip().lower() in {"1", "true", "yes"}
# Extra blocked file extensions (added to the built-in list).
BLOCKED_EXTENSIONS: list[str] = _csv("BLOCKED_EXTENSIONS", "")
# Optional VirusTotal API key for known-malware hash lookups.
VIRUSTOTAL_API_KEY: str = os.getenv("VIRUSTOTAL_API_KEY", "").strip()
FILESCAN_MAX_IMAGE_MB: int = _int("FILESCAN_MAX_IMAGE_MB", 8)
FILESCAN_BYPASS_MODS: bool = os.getenv("FILESCAN_BYPASS_MODS", "false").strip().lower() in {"1", "true", "yes"}

# ── Anti-manipulation / anti-scam tactics ────────────────────────────────
ANTIMANIP_ENABLED: bool = os.getenv("ANTIMANIP_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
# Channel where mods get a private alert about flagged messages.
MOD_ALERT_CHANNEL: str = os.getenv("MOD_ALERT_CHANNEL", "mod-alerts").strip()
# Roles pinged when an alert fires (comma-separated role names).
MOD_ROLES: list[str] = _csv("MOD_ROLES", "Moderator,Admin,Mod")
ANTIMANIP_BYPASS_MODS: bool = os.getenv("ANTIMANIP_BYPASS_MODS", "true").strip().lower() in {"1", "true", "yes"}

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

# ── Anti-cyberbullying ───────────────────────────────────────────────────
HARASS_FILTER_ENABLED: bool = os.getenv("HARASS_FILTER_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
# How long (seconds) to mute a repeat offender. Default 30 minutes.
HARASS_MUTE_SECONDS: int = _int("HARASS_MUTE_SECONDS", 1800)
# How long (seconds) a warning stays "active" before it resets.
HARASS_WARN_WINDOW_SECONDS: int = _int("HARASS_WARN_WINDOW_SECONDS", 3600)
HARASS_BYPASS_MODS: bool = os.getenv("HARASS_BYPASS_MODS", "true").strip().lower() in {"1", "true", "yes"}

# ── Profanity / slur / sexual-language filter ────────────────────────────
# Auto-deletes banned language, warns the member, and mutes on repeat strikes.
PROFANITY_FILTER_ENABLED: bool = os.getenv("PROFANITY_FILTER_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# How many banned words in one message before the bot acts. 1 = act on any.
PROFANITY_THRESHOLD: int = _int("PROFANITY_THRESHOLD", 1)
# Extra words to treat as profanity (comma-separated), added to the built-in list.
PROFANITY_EXTRA_WORDS: list[str] = _csv("PROFANITY_EXTRA_WORDS", "")
# Members with Manage Messages (mods/admins) are exempt when this is on.
PROFANITY_BYPASS_MODS: bool = os.getenv("PROFANITY_BYPASS_MODS", "true").strip().lower() in {"1", "true", "yes"}
# Strike system: this many strikes inside the rolling window → timeout.
PROFANITY_STRIKE_LIMIT: int = _int("PROFANITY_STRIKE_LIMIT", 3)
# Rolling window strikes are counted over (seconds). Default 1 hour.
PROFANITY_STRIKE_WINDOW_SECONDS: int = _int("PROFANITY_STRIKE_WINDOW_SECONDS", 3600)
# How long (seconds) the member is muted once they hit the strike limit. Default 15 min.
PROFANITY_MUTE_SECONDS: int = _int("PROFANITY_MUTE_SECONDS", 900)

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
# When YouTube bot-checks the host, fall back to SoundCloud for song SEARCHES so
# music still works without cookies. (Direct YouTube links can't fall back.)
MUSIC_SOUNDCLOUD_FALLBACK: bool = os.getenv("MUSIC_SOUNDCLOUD_FALLBACK", "true").strip().lower() in {"1", "true", "yes"}
# Optional role name that gates the control commands (skip/stop/pause/loop/…) so
# only DJs (or mods) can touch others' music. Blank = anyone can control.
MUSIC_DJ_ROLE: str = os.getenv("MUSIC_DJ_ROLE", "").strip()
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

# Private seven-deadly-sins correction nudges
SEVEN_SINS_DM_ENABLED: bool = os.getenv("SEVEN_SINS_DM_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
SEVEN_SINS_COOLDOWN_SECONDS: int = _int("SEVEN_SINS_COOLDOWN_SECONDS", 21600)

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

# Initiation ranks (activity XP -> roles)
RANKS_ENABLED: bool = os.getenv("RANKS_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
RANK_COOLDOWN_SECONDS: int = _int("RANK_COOLDOWN_SECONDS", 60)
# Role ladder as "RoleName:level" pairs; level = floor(sqrt(xp/100)).
RANK_LADDER: list[str] = _csv("RANK_LADDER", "Helper:1,Regular:3,Trusted:6,Steward:10,Elder:15")


# ── Welcome DMs + invite tracking / referral leaderboard ─────────────────
INVITES_ENABLED: bool = os.getenv("INVITES_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
WELCOME_DM_ENABLED: bool = os.getenv("WELCOME_DM_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
# Custom welcome DM text (blank = built-in #houseofasher message). The member's
# personal invite link is appended automatically.
WELCOME_DM_MESSAGE: str = os.getenv("WELCOME_DM_MESSAGE", "").strip()
# Channel where "X invited Y" join credits are posted. Blank = don't announce.
INVITE_LOG_CHANNEL: str = os.getenv("INVITE_LOG_CHANNEL", "invite-log").strip()


# ── Acoustic observation platform (/listen) ──────────────────────────────
# Deterministic control/storage/search/audit layer for authorized audio sessions.
# The bot cannot read your mic — capture needs a separate client, and transcription
# needs an external engine (off by default → sessions produce no transcripts).
LISTEN_ENABLED: bool = os.getenv("LISTEN_ENABLED", "true").strip().lower() in {"1", "true", "yes"}

# ── Daily sports-betting pick ────────────────────────────────────────────
# Consensus de-vig + line-shopping model on real odds (The Odds API, free key at
# https://the-odds-api.com). Off until ODDS_API_KEY is set. One pick per day per
# server, posted to SPORTS_PICKS_CHANNEL (falls back to any channel with "bet").
ODDS_API_KEY: str = os.getenv("ODDS_API_KEY", "").strip()
SPORTS_PICKS_ENABLED: bool = os.getenv("SPORTS_PICKS_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
SPORTS_PICKS_CHANNEL: str = os.getenv("SPORTS_PICKS_CHANNEL", "sports-betting").strip()
SPORTS_PICK_HOUR_UTC: int = _int("SPORTS_PICK_HOUR_UTC", 15)   # 15 UTC = 10am US Eastern
SPORTS_PICK_REGION: str = os.getenv("SPORTS_PICK_REGION", "us").strip()
SPORTS_PICK_SPORTS: list[str] = _csv(
    "SPORTS_PICK_SPORTS",
    "americanfootball_nfl,basketball_nba,baseball_mlb,icehockey_nhl,"
    "americanfootball_ncaaf,basketball_ncaab,soccer_epl,mma_mixed_martial_arts")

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
    if not MISTRAL_API_KEY:
        problems.append("MISTRAL_API_KEY is not set (Mistral powers Zafven's brain).")
    return problems
