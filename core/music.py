"""Resolve a YouTube (or search) query into a streamable audio track via yt-dlp.

Extraction is blocking, so it's run in a thread. We ask yt-dlp for the best audio
stream and hand its direct URL to FFmpeg — nothing is downloaded to disk. On cloud
hosts YouTube sometimes demands a sign-in ("confirm you're not a bot"); set
MUSIC_COOKIE_FILE to a cookies.txt export to get past that.
"""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field, replace

import config

log = logging.getLogger("zafven.music")

_cookie_tmp: str | None = None  # cached temp cookies file written from MUSIC_COOKIES


def _cookie_path() -> str:
    """A cookies.txt path from MUSIC_COOKIE_FILE, or one written from MUSIC_COOKIES."""
    global _cookie_tmp
    if config.MUSIC_COOKIE_FILE:
        return config.MUSIC_COOKIE_FILE
    content = config.MUSIC_COOKIES.strip()
    if not content:
        return ""
    if _cookie_tmp and os.path.exists(_cookie_tmp):
        return _cookie_tmp
    try:
        fd, path = tempfile.mkstemp(suffix=".txt", prefix="ytcookies_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content if content.endswith("\n") else content + "\n")
        _cookie_tmp = path
        return path
    except OSError as exc:
        log.warning("could not write cookies file: %s", exc)
        return ""

# Input options: reconnect so a transient blip doesn't kill playback; -nostdin so
# ffmpeg never blocks waiting on stdin.
FFMPEG_BEFORE_OPTIONS = "-nostdin -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"


def ffmpeg_options() -> str:
    """Build Discord-safe FFmpeg output options."""
    # aresample=async keeps the audio clock steady so streamed sources don't drift
    # into the buzzing / cutting-in-and-out you hear on weaker (mobile) connections.
    # It goes first so later effect filters run on already-resynced audio.
    filters = ["aresample=async=1:min_hard_comp=0.100000:first_pts=0"]
    if config.MUSIC_AUDIO_FILTER:
        filters.append(config.MUSIC_AUDIO_FILTER)
    return " ".join(["-vn", "-ac 2", "-ar 48000", f"-af {','.join(filters)}"])


@dataclass
class Track:
    title: str
    webpage_url: str
    stream_url: str
    duration: int          # seconds (0 if unknown / live)
    uploader: str
    thumbnail: str | None
    requester: str         # display name of whoever queued it
    requester_id: int = 0  # their Discord user id (for self-skip / DJ checks)
    # When stream_url was fetched. Direct media URLs expire (YouTube in hours,
    # SoundCloud in minutes), so a looped track must be re-resolved before replay.
    resolved_at: float = field(default_factory=time.time)


# Re-resolve any track whose stream URL is older than this before playing it.
STREAM_TTL_SECONDS = 20 * 60


def is_stale(track: "Track", now: float | None = None) -> bool:
    return ((now or time.time()) - track.resolved_at) > STREAM_TTL_SECONDS


async def refresh(track: "Track") -> "Track | None":
    """Fetch a fresh stream URL for an existing track (same page, same requester).
    Returns the refreshed track, or None if it can no longer be resolved."""
    fresh, _reason = await resolve(track.webpage_url, track.requester, track.requester_id)
    if fresh is None:
        return None
    return replace(track, stream_url=fresh.stream_url, resolved_at=time.time(),
                   duration=fresh.duration or track.duration)


# Player clients to try, in order. `android` first — it's what reliably got past
# YouTube's datacenter bot check before, so it's primary again; the rest are only
# fallbacks if android fails. Whichever first yields a stream wins.
_CLIENT_ATTEMPTS: list[list[str] | None] = [["android"], ["ios"], ["tv"], None, ["web"]]


def _ytdl_opts(player_clients: list[str] | None) -> dict:
    opts: dict = {
        "format": "bestaudio/best",
        "noplaylist": True,          # a radio/mix/playlist link resolves to its single video
        "quiet": True,
        "no_warnings": True,
        "default_search": "ytsearch",  # bare words → YouTube search
        "source_address": "0.0.0.0",
        "cachedir": False,
    }
    if player_clients:
        opts["extractor_args"] = {"youtube": {"player_client": player_clients}}
    cookie = _cookie_path()
    if cookie:
        opts["cookiefile"] = cookie
    proxy = getattr(config, "MUSIC_PROXY", "").strip()
    if proxy:  # route requests through a residential proxy to dodge datacenter blocks
        opts["proxy"] = proxy
    return opts


def _first_entry(info: dict | None) -> dict | None:
    """Collapse a search/playlist result down to its first real entry."""
    if not info:
        return None
    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        return entries[0] if entries else None
    return info


def _try(query: str, opts: dict) -> tuple[dict | None, str | None]:
    import yt_dlp  # imported lazily so the bot boots even if yt-dlp isn't installed
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = _first_entry(ydl.extract_info(query, download=False))
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    if info and info.get("url"):
        return info, None
    return None, "no matches found" if info is None else "no playable audio stream"


def _is_url(query: str) -> bool:
    return query.lower().startswith(("http://", "https://"))


def _is_youtube_url(query: str) -> bool:
    q = query.lower()
    return "youtube.com/watch" in q or "youtu.be/" in q or "youtube.com/shorts" in q or "music.youtube.com" in q


def _youtube_title(url: str) -> str | None:
    """Fetch a YouTube video's title via the public oembed endpoint. oembed isn't
    bot-checked like the player API, so this works even when extraction is blocked —
    letting us then find the same song on SoundCloud."""
    import json
    import urllib.parse
    import urllib.request
    try:
        api = "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": url, "format": "json"})
        req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 — fixed https host
            data = json.loads(resp.read().decode("utf-8"))
        title = (data.get("title") or "").strip()
        return title or None
    except Exception:  # noqa: BLE001
        return None


def _extract(query: str) -> tuple[dict | None, str | None]:
    """Resolve via YouTube (trying each player client); if that bot-checks/fails on
    a plain search, fall back to SoundCloud so music still works without cookies."""
    last_err: str | None = None
    # 1) YouTube — direct URL or default ytsearch, across the client fallbacks.
    for clients in _CLIENT_ATTEMPTS:
        info, err = _try(query, _ytdl_opts(clients))
        if info:
            return info, None
        last_err = err

    # 2) YouTube bot-checked us → find the song on SoundCloud instead (no datacenter
    #    bot check). For a bare search we use the words; for a YouTube LINK we fetch
    #    its title via oembed and search that.
    if getattr(config, "MUSIC_SOUNDCLOUD_FALLBACK", True):
        sc_query: str | None = None
        if not _is_url(query):
            sc_query = query
        elif _is_youtube_url(query):
            sc_query = _youtube_title(query)
        if sc_query:
            opts = _ytdl_opts(None)
            opts["default_search"] = "scsearch"
            info, err = _try(sc_query, opts)
            if info:
                return info, None
            last_err = err or last_err
    return None, last_err


async def resolve(query: str, requester: str, requester_id: int = 0) -> tuple["Track | None", str | None]:
    """Resolve a URL/search to a Track. Returns (track, None) or (None, reason)."""
    try:
        info, err = await asyncio.to_thread(_extract, query)
    except Exception as exc:  # noqa: BLE001
        log.info("music resolve crashed for %r: %s", query, exc)
        return None, str(exc)
    if not info:
        log.info("music resolve failed for %r: %s", query, err)
        return None, err
    return Track(
        title=info.get("title") or "unknown track",
        webpage_url=info.get("webpage_url") or query,
        stream_url=info["url"],
        duration=int(info.get("duration") or 0),
        uploader=info.get("uploader") or info.get("channel") or "",
        thumbnail=info.get("thumbnail"),
        requester=requester,
        requester_id=requester_id,
    ), None


def friendly_error(reason: str | None) -> str:
    """Turn a raw yt-dlp error into a short, actionable line for chat."""
    r = (reason or "").lower()
    if "sign in" in r or "not a bot" in r or "confirm you" in r:
        return ("YouTube is blocking this host with a bot check. try a plain **song search** "
                "instead of a YouTube link — searches fall back to SoundCloud automatically. "
                "to make YouTube *links* work, add cookies via `MUSIC_COOKIES` (see the README).")
    if "age" in r and "restrict" in r:
        return "that video is age-restricted — YouTube needs a `MUSIC_COOKIE_FILE` (cookies) to play it."
    if "private" in r:
        return "that video is private."
    if "unavailable" in r or "removed" in r or "no matches" in r or "no result" in r:
        return "couldn't find that — try a different link or search terms."
    if "no playable" in r:
        return "found it, but couldn't get a playable audio stream."
    return "couldn't find or load that. try a different link or search."


def fmt_duration(seconds: int) -> str:
    if not seconds:
        return "live / unknown"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
