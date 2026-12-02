"""Mirror a social account's posts — through each platform's official/public API.

Supported sources (detected from the link):
  • Bluesky   bsky.app/profile/<handle>          public AppView API, full history
  • Mastodon  <instance>/@<user>                 public API, full history
  • YouTube   youtube.com/@handle | /channel/UC…  Data API (YOUTUBE_API_KEY) for full
                                                 history; RSS (latest 15) without a key
  • X         x.com/<user> | twitter.com/<user>  X API v2 — needs X_BEARER_TOKEN on a
                                                 paid tier that allows reading timelines
  • RSS/Atom  any feed URL (blogs, Substack, …)  whatever the feed exposes

Not supported, deliberately: X Spaces transcripts (X's API exposes no recordings or
transcripts), and Instagram / TikTok / Facebook / Threads (no API for reading other
people's accounts; scraping violates their terms).

Every adapter yields `Post`s newest-first. Media is referenced by URL so Discord
embeds it from the original source rather than the bot re-hosting it.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin, urlparse

import aiohttp

UA = "zafven-mirror/1.0 (+discord bot; official APIs only)"
_TIMEOUT = aiohttp.ClientTimeout(total=25)
_MAX_BODY = 5 * 1024 * 1024        # a feed/API page larger than this is refused, not buffered


class ImportError_(Exception):
    """A source that can't be imported, with a human-readable reason."""


@dataclass
class Post:
    id: str
    url: str
    text: str
    created: datetime | None
    media: list[str] = field(default_factory=list)   # image/thumbnail URLs
    video_url: str = ""                              # link Discord can unfurl as a player


@dataclass
class Source:
    platform: str      # bluesky | mastodon | youtube | x | rss
    handle: str        # account identifier for that platform
    link: str          # the link the owner gave
    display: str = ""  # friendly name


# ── detection ────────────────────────────────────────────────────────────────
_UNSUPPORTED = {
    "instagram.com": "Instagram has no API for reading other people's accounts, and scraping it breaks their terms.",
    "tiktok.com": "TikTok has no API for reading other people's accounts, and scraping it breaks their terms.",
    "facebook.com": "Facebook has no API for reading other people's pages without their app approval.",
    "threads.net": "Threads has no public API for reading other accounts.",
}


def detect(link: str) -> Source:
    link = link.strip()
    if not re.match(r"^https?://", link):
        link = "https://" + link
    u = urlparse(link)
    host = (u.netloc or "").lower().removeprefix("www.").removeprefix("m.")
    path = u.path.strip("/")
    for bad, why in _UNSUPPORTED.items():
        if host.endswith(bad):
            raise ImportError_(why)
    if host == "bsky.app":
        m = re.match(r"profile/([^/]+)", path)
        if not m:
            raise ImportError_("use a Bluesky profile link like bsky.app/profile/name.bsky.social")
        return Source("bluesky", m.group(1), link)
    if host in ("x.com", "twitter.com"):
        if path.startswith("i/spaces") or "/spaces" in path:
            raise ImportError_("X doesn't expose Spaces recordings or transcripts through any API, "
                               "so Spaces can't be imported.")
        user = path.split("/")[0]
        if not user:
            raise ImportError_("use an X profile link like x.com/username")
        return Source("x", user.lstrip("@"), link)
    if host in ("youtube.com", "youtu.be") or host.endswith(".youtube.com"):
        if path.startswith("channel/"):
            return Source("youtube", path.split("/")[1], link)
        if path.startswith("@"):
            return Source("youtube", path.split("/")[0], link)
        raise ImportError_("use a YouTube channel link like youtube.com/@handle or youtube.com/channel/UC…")
    m = re.match(r"@([^/@]+)$", path)
    if m:   # Mastodon-style profile on any instance
        return Source("mastodon", f"{m.group(1)}@{host}", link)
    return Source("rss", link, link)   # last resort: treat it as a feed URL


async def _assert_public_host(url: str) -> None:
    """Refuse links that resolve to private/loopback/link-local addresses, so a feed
    or instance URL can't be used to reach the host's internal network."""
    host = urlparse(url).hostname or ""
    if not host:
        raise ImportError_("that link has no host.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        raise ImportError_("that host couldn't be found.") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            raise ImportError_("that link points at a private network address, so i won't fetch it.")


async def _read_capped(resp: aiohttp.ClientResponse) -> bytes:
    body = await resp.content.read(_MAX_BODY + 1)
    if len(body) > _MAX_BODY:
        raise ImportError_("that source returned too much data to import safely.")
    return body


# ── adapters ─────────────────────────────────────────────────────────────────
def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


async def _json(session: aiohttp.ClientSession, url: str, params=None, headers=None):
    async with session.get(url, params=params, headers=headers, timeout=_TIMEOUT) as r:
        if r.status == 404:
            raise ImportError_("that account wasn't found.")
        if r.status in (401, 403):
            raise ImportError_("the platform refused access (missing or insufficient API key).")
        if r.status == 429:
            raise ImportError_("the platform is rate-limiting requests — i'll try again later.")
        if r.status != 200:
            raise ImportError_(f"the platform answered {r.status}.")
        try:
            return json.loads(await _read_capped(r))
        except ValueError:
            raise ImportError_("the platform sent a reply i couldn't read.") from None


async def bluesky(session, src: Source, limit: int) -> list[Post]:
    base = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
    posts, cursor = [], None
    while len(posts) < limit:
        params = {"actor": src.handle, "limit": 100, "filter": "posts_no_replies"}
        if cursor:
            params["cursor"] = cursor
        data = await _json(session, base, params)
        for item in data.get("feed", []):
            if item.get("reason"):          # a repost of someone else
                continue
            p = item.get("post", {})
            rec = p.get("record", {})
            rkey = p.get("uri", "").rsplit("/", 1)[-1]
            handle = p.get("author", {}).get("handle", src.handle)
            src.display = src.display or p.get("author", {}).get("displayName") or handle
            embed = p.get("embed") or {}
            media = [i.get("fullsize") for i in (embed.get("images") or []) if i.get("fullsize")]
            media += [i.get("fullsize") for i in ((embed.get("media") or {}).get("images") or [])
                      if i.get("fullsize")]
            url = f"https://bsky.app/profile/{handle}/post/{rkey}"
            video = url if "video" in (embed.get("$type") or "") else ""
            posts.append(Post(p.get("uri", url), url, rec.get("text", ""),
                              _dt(rec.get("createdAt")), media, video))
            if len(posts) >= limit:
                break
        cursor = data.get("cursor")
        if not cursor:
            break
    return posts


async def mastodon(session, src: Source, limit: int) -> list[Post]:
    user, host = src.handle.split("@", 1)
    await _assert_public_host(f"https://{host}")
    acct = await _json(session, f"https://{host}/api/v1/accounts/lookup", {"acct": user})
    src.display = src.display or acct.get("display_name") or user
    posts, max_id = [], None
    while len(posts) < limit:
        params = {"limit": 40, "exclude_replies": "true", "exclude_reblogs": "true"}
        if max_id:
            params["max_id"] = max_id
        page = await _json(session, f"https://{host}/api/v1/accounts/{acct['id']}/statuses", params)
        if not page:
            break
        for st in page:
            text = re.sub(r"<br\s*/?>", "\n", st.get("content", ""))
            text = re.sub(r"</p>\s*<p>", "\n\n", text)
            text = re.sub(r"<[^>]+>", "", text)
            imgs = [m.get("url") for m in st.get("media_attachments", []) if m.get("type") == "image"]
            vid = next((m.get("url") for m in st.get("media_attachments", [])
                        if m.get("type") in ("video", "gifv")), "")
            posts.append(Post(st["id"], st.get("url") or st.get("uri", ""), text,
                              _dt(st.get("created_at")), imgs, vid or ""))
            if len(posts) >= limit:
                break
        max_id = page[-1]["id"]
    return posts


async def youtube(session, src: Source, limit: int, api_key: str) -> list[Post]:
    if api_key:
        params = {"part": "contentDetails,snippet", "key": api_key}
        if src.handle.startswith("UC"):
            params["id"] = src.handle
        else:
            params["forHandle"] = src.handle
        ch = await _json(session, "https://www.googleapis.com/youtube/v3/channels", params)
        items = ch.get("items") or []
        if not items:
            raise ImportError_("that YouTube channel wasn't found.")
        src.display = src.display or items[0]["snippet"]["title"]
        uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        posts, token = [], None
        while len(posts) < limit:
            p = {"part": "snippet", "playlistId": uploads, "maxResults": 50, "key": api_key}
            if token:
                p["pageToken"] = token
            data = await _json(session, "https://www.googleapis.com/youtube/v3/playlistItems", p)
            for it in data.get("items", []):
                sn = it["snippet"]
                vid = sn.get("resourceId", {}).get("videoId", "")
                thumb = (sn.get("thumbnails", {}).get("high") or {}).get("url")
                url = f"https://www.youtube.com/watch?v={vid}"
                posts.append(Post(vid, url, f"**{sn.get('title', '')}**\n{sn.get('description', '')[:500]}",
                                  _dt(sn.get("publishedAt")), [thumb] if thumb else [], url))
                if len(posts) >= limit:
                    break
            token = data.get("nextPageToken")
            if not token:
                break
        return posts
    if not src.handle.startswith("UC"):
        raise ImportError_("for a youtube.com/@handle link, set YOUTUBE_API_KEY "
                           "(or use the youtube.com/channel/UC… link for the latest 15 videos).")
    feed = f"https://www.youtube.com/feeds/videos.xml?channel_id={src.handle}"
    return (await rss(session, Source("rss", feed, feed), limit))


async def x_timeline(session, src: Source, limit: int, bearer: str) -> list[Post]:
    if not bearer:
        raise ImportError_("X needs an X API bearer token (X_BEARER_TOKEN) on a paid tier that "
                           "allows reading timelines. without one, X can't be imported legitimately.")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", src.handle):
        raise ImportError_("that doesn't look like an X username.")
    h = {"Authorization": f"Bearer {bearer}", "User-Agent": UA}
    user = await _json(session, f"https://api.twitter.com/2/users/by/username/{src.handle}", headers=h)
    uid = user["data"]["id"]
    src.display = src.display or user["data"].get("name", src.handle)
    posts, token = [], None
    while len(posts) < limit:
        p = {"max_results": 100, "exclude": "retweets,replies", "tweet.fields": "created_at",
             "expansions": "attachments.media_keys", "media.fields": "url,preview_image_url,type"}
        if token:
            p["pagination_token"] = token
        data = await _json(session, f"https://api.twitter.com/2/users/{uid}/tweets", p, headers=h)
        media = {m["media_key"]: m for m in (data.get("includes", {}) or {}).get("media", [])}
        for t in data.get("data", []) or []:
            keys = (t.get("attachments") or {}).get("media_keys", [])
            imgs = [media[k].get("url") or media[k].get("preview_image_url") for k in keys if k in media]
            url = f"https://x.com/{src.handle}/status/{t['id']}"
            has_video = any(media.get(k, {}).get("type") in ("video", "animated_gif") for k in keys)
            posts.append(Post(t["id"], url, t.get("text", ""), _dt(t.get("created_at")),
                              [i for i in imgs if i], url if has_video else ""))
            if len(posts) >= limit:
                break
        token = (data.get("meta") or {}).get("next_token")
        if not token:
            break
    return posts


_ATOM = "{http://www.w3.org/2005/Atom}"
_MEDIA = "{http://search.yahoo.com/mrss/}"


async def rss(session, src: Source, limit: int) -> list[Post]:
    # follow redirects by hand (max 4) so every hop is checked — a public URL must not
    # be able to bounce the request to a private address
    url = src.handle
    for _hop in range(5):
        await _assert_public_host(url)
        async with session.get(url, headers={"User-Agent": UA}, timeout=_TIMEOUT,
                               allow_redirects=False) as r:
            if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                url = urljoin(url, r.headers["Location"])
                if not url.lower().startswith(("http://", "https://")):
                    raise ImportError_("that feed redirects somewhere i can't follow.")
                continue
            if r.status != 200:
                raise ImportError_(
                    f"that link isn't a supported profile and didn't return a feed ({r.status}).")
            body = (await _read_capped(r)).decode(r.charset or "utf-8", errors="replace")
            break
    else:
        raise ImportError_("that feed redirects too many times.")
    return parse_feed(body, src, limit)


def parse_feed(body: str, src: Source, limit: int) -> list[Post]:
    # RSS/Atom never need a DTD. Refusing one closes off entity-expansion and
    # external-entity tricks before the parser ever sees them.
    head = body[:4096].lower()
    if "<!doctype" in head or "<!entity" in head:
        raise ImportError_("that feed uses XML features i don't accept (DOCTYPE/ENTITY).")
    try:
        root = ET.fromstring(body)  # noqa: S314 — DTDs rejected above; size capped by the fetcher
    except ET.ParseError:
        raise ImportError_("that link isn't a supported profile or an RSS/Atom feed.") from None
    posts: list[Post] = []
    if root.tag.endswith("rss"):
        ch = root.find("channel")
        src.display = src.display or (ch.findtext("title") if ch is not None else "") or src.link
        for it in (ch.findall("item") if ch is not None else [])[:limit]:
            link = it.findtext("link") or ""
            text = re.sub(r"<[^>]+>", "", it.findtext("description") or "")
            enc = it.find("enclosure")
            media = [enc.get("url")] if enc is not None and (enc.get("type") or "").startswith("image") else []
            created = None
            if it.findtext("pubDate"):
                from email.utils import parsedate_to_datetime
                try:
                    created = parsedate_to_datetime(it.findtext("pubDate"))
                except (TypeError, ValueError):
                    created = None
            posts.append(Post(it.findtext("guid") or link, link,
                              f"**{it.findtext('title') or ''}**\n{text[:800]}", created, media))
    elif root.tag == f"{_ATOM}feed":
        src.display = src.display or root.findtext(f"{_ATOM}title") or src.link
        for e in root.findall(f"{_ATOM}entry")[:limit]:
            link_el = e.find(f"{_ATOM}link")
            link = link_el.get("href") if link_el is not None else ""
            group = e.find(f"{_MEDIA}group")
            thumb = group.find(f"{_MEDIA}thumbnail") if group is not None else None
            desc = group.findtext(f"{_MEDIA}description") if group is not None else ""
            media = [thumb.get("url")] if thumb is not None else []
            is_video = "youtube.com/watch" in (link or "")
            posts.append(Post(e.findtext(f"{_ATOM}id") or link, link,
                              f"**{e.findtext(f'{_ATOM}title') or ''}**\n{(desc or '')[:500]}",
                              _dt(e.findtext(f"{_ATOM}published")), media, link if is_video else ""))
    else:
        raise ImportError_("that link isn't a supported profile or an RSS/Atom feed.")
    return posts


async def fetch(src: Source, limit: int, *, youtube_key: str = "", x_bearer: str = "") -> list[Post]:
    """Newest-first posts for a source, up to `limit`."""
    async with aiohttp.ClientSession(headers={"User-Agent": UA}, trust_env=True) as session:
        if src.platform == "bluesky":
            return await bluesky(session, src, limit)
        if src.platform == "mastodon":
            return await mastodon(session, src, limit)
        if src.platform == "youtube":
            return await youtube(session, src, limit, youtube_key)
        if src.platform == "x":
            return await x_timeline(session, src, limit, x_bearer)
        return await rss(session, src, limit)
