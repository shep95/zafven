"""Music — Zafven joins a voice channel and plays audio from YouTube / search.

`/play <url or search>` joins your VC, resolves the audio with yt-dlp, streams it
through FFmpeg, and queues anything you add while a track is playing. `/skip`,
`/pause`, `/resume`, `/queue`, `/nowplaying`, `/volume`, and `/stop` (stop + leave)
round it out.

Runtime needs: FFmpeg + PyNaCl (already required for voice) and `yt-dlp`.
Note: this shares the one voice client with `/vc` TTS — if speak-mode is on it can
talk over the music, so use `/vc speak off` (or a music-only bot) for pure playback.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

import config
from core import music, store

log = logging.getLogger("zafven.music")

_NS_247 = "music_247"   # store namespace: {"channel_id": int} per guild
_NS_DEFAULT_PLAYLIST = "music_default_playlist"  # {"queries": [str]}
_NS_USER_PLAYLISTS = "music_user_playlists"      # {user_id: {"queries": [str]}}


class _GuildState:
    __slots__ = ("queue", "current", "lock", "channel_id", "volume", "loop_mode",
                 "skip_flag", "stay", "home_channel_id", "started_at", "fail_streak",
                 "announced_url")

    def __init__(self) -> None:
        self.queue: collections.deque[music.Track] = collections.deque()
        self.current: music.Track | None = None
        self.lock = asyncio.Lock()
        self.channel_id: int | None = None   # where to post "now playing"
        self.volume: float = 1.0
        self.loop_mode: str = "off"          # off | track | queue
        self.skip_flag: bool = False         # set by /skip so a loop doesn't replay it
        self.stay: bool = False              # 24/7 mode — stay in the VC + rejoin
        self.home_channel_id: int | None = None  # the VC to hold / rejoin in 24/7 mode
        self.started_at: float = 0.0         # monotonic time the current track began
        self.fail_streak: int = 0            # consecutive instant stream failures
        self.announced_url: str = ""         # last "now playing" posted (no repeat spam)


class MusicError(Exception):
    """Reserved for future explicit failures."""


# If we attempt this many rejoins inside the window, 24/7 is flapping (bad perms,
# stale voice session, …) — give up so the bot doesn't join/leave in a loop.
_REJOIN_MAX = 3
_REJOIN_WINDOW = 120.0  # 3 rejoins in 2 min = flapping → disable 24/7 to stop the loop

# A track that "ends" this soon after starting didn't finish — its stream failed
# (expired URL, YouTube bot-check, network). Repeated failures back off instead of
# spinning through the queue; retries continue until a user stops the music.
_QUICK_FAIL_SECONDS = 8.0
_FAIL_BACKOFF_START = 15.0
_FAIL_BACKOFF_MAX = 300.0


class MusicCog(commands.Cog):
    defaultmusic = app_commands.Group(
        name="defaultmusic",
        description="Server-owner default music playlist controls.",
        guild_only=True,
    )
    playlist = app_commands.Group(
        name="playlist",
        description="Your personal looping music playlist.",
        guild_only=True,
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._states: dict[int, _GuildState] = {}
        self._rejoin_hist: dict[int, list[float]] = {}  # guild_id -> recent rejoin attempt times
        self._restored = False                          # on_ready runs the restore once
        self._share_requests: dict[tuple[int, int], tuple[int, list[str]]] = {}

    def _state(self, guild_id: int) -> _GuildState:
        return self._states.setdefault(guild_id, _GuildState())

    def is_active(self, guild_id: int) -> bool:
        """True if music is playing or queued — used to keep the VC music-only."""
        st = self._states.get(guild_id)
        return bool(st and (st.current is not None or st.queue))

    def _can_control(self, interaction: discord.Interaction, *, allow_requester: bool = False) -> bool:
        """DJ gate: with MUSIC_DJ_ROLE set, only DJs/mods (or, optionally, the
        requester of the current song) may run control commands. Blank = open."""
        dj = config.MUSIC_DJ_ROLE.strip()
        if not dj:
            return True
        member = interaction.user
        if isinstance(member, discord.Member):
            perms = member.guild_permissions
            if perms.manage_guild or perms.manage_channels:
                return True
            if any(r.name.lower() == dj.lower() for r in member.roles):
                return True
        if allow_requester:
            st = self._states.get(interaction.guild.id)
            if st and st.current and st.current.requester_id == member.id:
                return True
        return False

    async def _deny(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            f"🎧 that's DJ-only — you need the **{config.MUSIC_DJ_ROLE}** role (or mod perms).",
            ephemeral=True)

    async def _connect(self, interaction: discord.Interaction):
        """Join the caller's voice channel (or move to it). Returns (vc, error)."""
        voice = getattr(interaction.user, "voice", None)
        if not voice or not voice.channel:
            return None, "join a voice channel first, then call me in."
        channel = voice.channel
        vc = interaction.guild.voice_client
        # Heal a stale/dead connection (a leftover from a drop) so it doesn't block plays.
        if vc is not None and not vc.is_connected():
            try:
                await vc.disconnect(force=True)
            except Exception:  # noqa: BLE001
                pass
            vc = None
        try:
            if vc and vc.channel == channel:
                return vc, None
            if vc:
                return None, (
                    f"I'm already connected to **{vc.channel.name}** in this server. "
                    "Discord allows one voice connection per bot account per server; "
                    "I can be in multiple servers at once, but not two VCs in this server."
                )
            return await channel.connect(timeout=20.0, reconnect=True), None
        except asyncio.TimeoutError:
            return None, "voice connection timed out — try again in a moment."
        except discord.ClientException as exc:
            return None, f"couldn't join ({exc})."
        except Exception as exc:  # noqa: BLE001 — PyNaCl/ffmpeg missing, etc.
            return None, f"voice isn't available ({exc.__class__.__name__}). is PyNaCl/ffmpeg installed?"

    # ── playback engine ──────────────────────────────────────────────────
    async def _start_next(self, guild: discord.Guild) -> music.Track | None:
        """Pop the next track and start playing it. Returns the track, or None if idle."""
        state = self._state(guild.id)
        async with state.lock:
            vc = guild.voice_client
            # No usable connection → leave the queue intact and bail.
            if vc is None or not vc.is_connected():
                state.current = None
                return None
            # Something is genuinely playing/paused — don't interrupt or double-start.
            if vc.is_playing() or vc.is_paused():
                return None
            if not state.queue:
                state.current = None
                return None

            # PEEK — do NOT remove the track from the queue until it actually starts
            # playing. That way a failed vc.play (e.g. a stale connection) never
            # vanishes the song.
            track = state.queue[0]
            # Direct stream URLs expire; a looped or long-queued track needs a fresh
            # one or FFmpeg is refused and the song "ends" instantly.
            if music.is_stale(track):
                fresh = await music.refresh(track)
                if fresh is not None and state.queue and state.queue[0] is track:
                    state.queue[0] = fresh
                    track = fresh
                if vc is None or not vc.is_connected() or vc.is_playing() or vc.is_paused():
                    return None
            try:
                source = discord.FFmpegPCMAudio(
                    track.stream_url,
                    before_options=music.FFMPEG_BEFORE_OPTIONS,
                    options=music.ffmpeg_options())
                source = discord.PCMVolumeTransformer(source, volume=state.volume)
            except Exception as exc:  # noqa: BLE001 — this track's source is genuinely bad
                log.warning("failed to build audio source: %s", exc)
                state.queue.popleft()  # drop the bad track and move on
                state.current = None
                self.bot.loop.create_task(self._start_next(guild))
                return None

            def _after(err: Exception | None) -> None:
                if err:
                    log.warning("playback error in %s: %s", guild.id, err)
                self.bot.loop.call_soon_threadsafe(
                    lambda: self.bot.loop.create_task(self._on_track_end(guild)))

            try:
                vc.play(source, after=_after)
            except discord.ClientException as exc:
                # Not-connected / already-playing — keep the track queued (don't lose
                # it) and don't crash the advance chain.
                log.warning("vc.play failed in %s: %s — keeping track queued", guild.id, exc)
                return None
            # Started successfully — now it's safe to remove it from the queue.
            state.queue.popleft()
            state.current = track
            state.started_at = time.monotonic()
            return track

    async def _on_track_end(self, guild: discord.Guild) -> None:
        try:
            await self._advance(guild)
        except Exception:  # noqa: BLE001 — a crash here would freeze the queue + loop
            log.exception("advance failed in %s; retrying once", guild.id)
            try:
                await self._advance(guild)
            except Exception:  # noqa: BLE001
                log.exception("advance retry failed in %s", guild.id)

    async def _advance(self, guild: discord.Guild) -> None:
        state = self._state(guild.id)
        finished = state.current
        skipping = state.skip_flag
        state.skip_flag = False
        vc = guild.voice_client

        # The voice connection dropped mid-song (24/7 rejoin, network blip). That's
        # not the song finishing — keep it at the front so playback resumes on rejoin,
        # and don't announce a false "queue finished".
        if vc is None or not vc.is_connected():
            if finished is not None and not skipping:
                state.queue.appendleft(finished)
            state.current = None
            return

        # Did the track actually play, or did its stream fail instantly?
        played = time.monotonic() - state.started_at if state.started_at else 0.0
        quick_fail = (finished is not None and not skipping and played < _QUICK_FAIL_SECONDS
                      and (finished.duration == 0 or finished.duration > _QUICK_FAIL_SECONDS * 2))
        if quick_fail:
            state.fail_streak += 1
            finished.resolved_at = 0.0          # force a fresh stream URL next time
        elif finished is not None:
            state.fail_streak = 0

        if finished is not None:
            if quick_fail and state.fail_streak < 2:
                state.queue.appendleft(finished)    # one retry of the same song, fresh URL
            elif quick_fail:
                if state.loop_mode in ("track", "queue"):
                    state.queue.append(finished)    # keep it in rotation, try the others
                # loop off: drop the dead track and move on
            elif state.loop_mode == "track" and not skipping:
                state.queue.appendleft(finished)    # replay the same song
            elif state.loop_mode == "queue":
                state.queue.append(finished)        # back of the rotation
        state.current = None

        # Several failures in a row: wait (15s, 30s, … up to 5 min) instead of spinning.
        if state.fail_streak >= 3 and state.queue:
            delay = min(_FAIL_BACKOFF_MAX, _FAIL_BACKOFF_START * 2 ** (state.fail_streak - 3))
            if state.fail_streak == 3:
                await self._notice(guild, "⚠️ streams keep failing (likely YouTube blocking this "
                                          "host, or a network blip) — i'll keep retrying on my own. "
                                          "`/stop` ends it.")
            self.bot.loop.create_task(self._retry_after(guild, delay))
            return

        track = await self._start_next(guild)
        if track is not None:
            await self._announce(guild, track)
        elif not state.queue:
            state.announced_url = ""
            await self._notice(guild, "✅ queue finished — use `/play` for more, or `/stop` to clear off.")

    async def _retry_after(self, guild: discord.Guild, delay: float) -> None:
        await asyncio.sleep(delay)
        vc = guild.voice_client
        if vc is None or not vc.is_connected() or vc.is_playing() or vc.is_paused():
            return
        track = await self._start_next(guild)
        if track is not None:
            await self._announce(guild, track)

    async def _announce(self, guild: discord.Guild, track: music.Track) -> None:
        """Post 'now playing' only when the song changes — a looped song doesn't spam."""
        state = self._state(guild.id)
        if track.webpage_url == state.announced_url:
            return
        state.announced_url = track.webpage_url
        channel = guild.get_channel(state.channel_id) if state.channel_id else None
        if isinstance(channel, discord.abc.Messageable):
            try:
                await channel.send(embed=self._now_playing_embed(track))
            except discord.HTTPException:
                pass

    async def _notice(self, guild: discord.Guild, text: str) -> None:
        state = self._state(guild.id)
        channel = guild.get_channel(state.channel_id) if state.channel_id else None
        if isinstance(channel, discord.abc.Messageable):
            try:
                await channel.send(text)
            except discord.HTTPException:
                pass

    def _now_playing_embed(self, track: music.Track) -> discord.Embed:
        embed = discord.Embed(
            title="🎵 now playing",
            description=f"**[{track.title}]({track.webpage_url})**",
            color=discord.Color.purple())
        embed.add_field(name="length", value=music.fmt_duration(track.duration))
        if track.uploader:
            embed.add_field(name="channel", value=track.uploader[:100])
        embed.add_field(name="requested by", value=track.requester)
        if track.thumbnail:
            embed.set_thumbnail(url=track.thumbnail)
        return embed

    # ── commands ─────────────────────────────────────────────────────────
    async def _enqueue(self, interaction: discord.Interaction, query: str, *, front: bool) -> None:
        """Shared body for /play and /playnext. `front=True` jumps the queue."""
        if not config.MUSIC_ENABLED:
            await interaction.response.send_message("🎵 music is disabled on this server.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        vc, err = await self._connect(interaction)
        if err:
            await interaction.followup.send(f"❌ {err}")
            return

        state = self._state(interaction.guild.id)
        if len(state.queue) >= config.MUSIC_MAX_QUEUE:
            await interaction.followup.send(f"❌ the queue is full ({config.MUSIC_MAX_QUEUE}).")
            return
        # A deliberate /play is normal playback — clear any leftover loop (e.g. from a
        # /playlist or /defaultmusic start) so your song doesn't get stuck repeating.
        state.loop_mode = "off"

        track, reason = await music.resolve(query.strip(), requester=interaction.user.display_name,
                                            requester_id=interaction.user.id)
        if track is None:
            await interaction.followup.send(f"❌ {music.friendly_error(reason)}")
            return

        state.channel_id = interaction.channel_id
        if front:
            state.queue.appendleft(track)
        else:
            state.queue.append(track)

        # If nothing is actually playing, start now. Reconcile a stale `current`
        # first: if the voice client isn't playing, a previous track is dead/stuck,
        # so clear it — otherwise every new /play would just pile into the queue.
        if not vc.is_playing() and not vc.is_paused():
            state.current = None
            started = await self._start_next(interaction.guild)
            if started is not None:
                self._state(interaction.guild.id).announced_url = started.webpage_url
                await interaction.followup.send(embed=self._now_playing_embed(started))
                return
        where = "up next" if front else f"position {len(state.queue)} in line"
        await interaction.followup.send(
            f"➕ queued **{track.title}** ({music.fmt_duration(track.duration)}) — {where}.")

    async def _load_default_queries(self, guild: discord.Guild) -> list[str]:
        s = await store.get_store(guild)
        data = s.get(_NS_DEFAULT_PLAYLIST, {}) or {}
        return [str(q) for q in data.get("queries", []) if str(q).strip()]

    async def _save_default_queries(self, guild: discord.Guild, queries: list[str]) -> None:
        s = await store.get_store(guild)
        await s.set(_NS_DEFAULT_PLAYLIST, {"queries": queries})

    async def _load_user_queries(self, guild: discord.Guild, user_id: int) -> list[str]:
        s = await store.get_store(guild)
        data = s.get(_NS_USER_PLAYLISTS, {}) or {}
        mine = data.get(str(user_id), {}) or {}
        return [str(q) for q in mine.get("queries", []) if str(q).strip()]

    async def _save_user_queries(self, guild: discord.Guild, user_id: int, queries: list[str]) -> None:
        s = await store.get_store(guild)
        data = dict(s.get(_NS_USER_PLAYLISTS, {}) or {})
        data[str(user_id)] = {"queries": queries}
        await s.set(_NS_USER_PLAYLISTS, data)

    def _is_server_owner(self, interaction: discord.Interaction) -> bool:
        return bool(interaction.guild and interaction.user.id == interaction.guild.owner_id)

    async def _queue_queries(self, interaction: discord.Interaction, queries: list[str], label: str) -> None:
        if not queries:
            await interaction.followup.send(f"{label} is empty.", ephemeral=True)
            return
        vc, err = await self._connect(interaction)
        if err:
            await interaction.followup.send(f"❌ {err}")
            return
        state = self._state(interaction.guild.id)
        state.channel_id = interaction.channel_id
        state.loop_mode = "queue"
        added = 0
        for query in queries[:config.MUSIC_MAX_QUEUE]:
            track, reason = await music.resolve(
                query,
                requester=interaction.user.display_name,
                requester_id=interaction.user.id,
            )
            if track is None:
                log.info("playlist item skipped (%s): %s", query, reason)
                continue
            state.queue.append(track)
            added += 1
        if added == 0:
            await interaction.followup.send(f"I couldn't resolve any songs in {label}.")
            return
        if not vc.is_playing() and not vc.is_paused() and state.current is None:
            started = await self._start_next(interaction.guild)
            if started is not None:
                state.announced_url = started.webpage_url
                await interaction.followup.send(
                    f"Started **{label}** on loop.", embed=self._now_playing_embed(started))
                return
        await interaction.followup.send(f"Queued **{added}** songs from **{label}** and set loop to queue.")

    @app_commands.command(name="play", description="Play a song in your voice channel (YouTube link or search).")
    @app_commands.describe(query="A YouTube/URL link, or words to search for.")
    @app_commands.guild_only()
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        await self._enqueue(interaction, query, front=False)

    @app_commands.command(name="playnext", description="Queue a song to play NEXT (jumps the line).")
    @app_commands.describe(query="A YouTube/URL link, or words to search for.")
    @app_commands.guild_only()
    async def playnext(self, interaction: discord.Interaction, query: str) -> None:
        await self._enqueue(interaction, query, front=True)

    @defaultmusic.command(name="add", description="Server owner: add a query to the server default playlist.")
    @app_commands.describe(query="A YouTube link or search query.")
    async def default_add(self, interaction: discord.Interaction, query: str) -> None:
        if not self._is_server_owner(interaction):
            await interaction.response.send_message("Only the server creator can set default music.", ephemeral=True)
            return
        queries = await self._load_default_queries(interaction.guild)
        queries.append(query.strip())
        await self._save_default_queries(interaction.guild, queries)
        await interaction.response.send_message(f"Default music now has **{len(queries)}** queries.", ephemeral=True)

    @defaultmusic.command(name="list", description="Server owner: list the server default playlist queries.")
    async def default_list(self, interaction: discord.Interaction) -> None:
        if not self._is_server_owner(interaction):
            await interaction.response.send_message("Only the server creator can view default music.", ephemeral=True)
            return
        queries = await self._load_default_queries(interaction.guild)
        body = "\n".join(f"{i}. {q}" for i, q in enumerate(queries, 1)) or "No default music set."
        await interaction.response.send_message(body[:1900], ephemeral=True)

    @defaultmusic.command(name="remove", description="Server owner: remove a default playlist query by number.")
    async def default_remove(self, interaction: discord.Interaction, position: int) -> None:
        if not self._is_server_owner(interaction):
            await interaction.response.send_message("Only the server creator can set default music.", ephemeral=True)
            return
        queries = await self._load_default_queries(interaction.guild)
        if position < 1 or position > len(queries):
            await interaction.response.send_message("No default query at that position.", ephemeral=True)
            return
        gone = queries.pop(position - 1)
        await self._save_default_queries(interaction.guild, queries)
        await interaction.response.send_message(f"Removed `{gone}`.", ephemeral=True)

    @defaultmusic.command(name="clear", description="Server owner: clear the server default playlist.")
    async def default_clear(self, interaction: discord.Interaction) -> None:
        if not self._is_server_owner(interaction):
            await interaction.response.send_message("Only the server creator can set default music.", ephemeral=True)
            return
        await self._save_default_queries(interaction.guild, [])
        await interaction.response.send_message("Default music cleared.", ephemeral=True)

    @defaultmusic.command(name="start", description="Start the server default playlist on loop.")
    async def default_start(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        await self._queue_queries(interaction, await self._load_default_queries(interaction.guild),
                                  "server default music")

    @playlist.command(name="add", description="Add a query to your personal playlist.")
    @app_commands.describe(query="A YouTube link or search query.")
    async def playlist_add(self, interaction: discord.Interaction, query: str) -> None:
        queries = await self._load_user_queries(interaction.guild, interaction.user.id)
        queries.append(query.strip())
        await self._save_user_queries(interaction.guild, interaction.user.id, queries)
        await interaction.response.send_message(f"Your playlist now has **{len(queries)}** queries.", ephemeral=True)

    @playlist.command(name="list", description="List your personal playlist queries.")
    async def playlist_list(self, interaction: discord.Interaction) -> None:
        queries = await self._load_user_queries(interaction.guild, interaction.user.id)
        body = "\n".join(f"{i}. {q}" for i, q in enumerate(queries, 1)) or "Your playlist is empty."
        await interaction.response.send_message(body[:1900], ephemeral=True)

    @playlist.command(name="remove", description="Remove one query from your personal playlist.")
    async def playlist_remove(self, interaction: discord.Interaction, position: int) -> None:
        queries = await self._load_user_queries(interaction.guild, interaction.user.id)
        if position < 1 or position > len(queries):
            await interaction.response.send_message("No playlist query at that position.", ephemeral=True)
            return
        gone = queries.pop(position - 1)
        await self._save_user_queries(interaction.guild, interaction.user.id, queries)
        await interaction.response.send_message(f"Removed `{gone}`.", ephemeral=True)

    @playlist.command(name="clear", description="Clear your personal playlist.")
    async def playlist_clear(self, interaction: discord.Interaction) -> None:
        await self._save_user_queries(interaction.guild, interaction.user.id, [])
        await interaction.response.send_message("Your playlist is cleared.", ephemeral=True)

    @playlist.command(name="start", description="Start your playlist, or the server default if yours is empty.")
    async def playlist_start(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        queries = await self._load_user_queries(interaction.guild, interaction.user.id)
        label = "your playlist"
        if not queries:
            queries = await self._load_default_queries(interaction.guild)
            label = "server default music"
        await self._queue_queries(interaction, queries, label)

    @playlist.command(name="share", description="Ask another person in VC to listen to your playlist with you.")
    @app_commands.describe(member="The person you want to share your playlist with.")
    async def playlist_share(self, interaction: discord.Interaction, member: discord.Member) -> None:
        queries = await self._load_user_queries(interaction.guild, interaction.user.id)
        if not queries:
            await interaction.response.send_message("Build your playlist first with `/playlist add`.", ephemeral=True)
            return
        self._share_requests[(interaction.guild.id, member.id)] = (interaction.user.id, queries)
        try:
            await member.send(
                f"{interaction.user.display_name} wants to share their Zafven music with you in "
                f"**{interaction.guild.name}**. Join the VC and run `/playlist accept` there to listen together."
            )
        except discord.HTTPException:
            pass
        await interaction.response.send_message(f"Sent {member.display_name} a listen-together request.", ephemeral=True)

    @playlist.command(name="accept", description="Accept a pending shared-playlist request.")
    async def playlist_accept(self, interaction: discord.Interaction) -> None:
        pending = self._share_requests.pop((interaction.guild.id, interaction.user.id), None)
        if pending is None:
            await interaction.response.send_message("You do not have a pending music share request.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        sharer_id, queries = pending
        label = f"shared playlist from <@{sharer_id}>"
        await self._queue_queries(interaction, queries, label)

    @playlist.command(name="reject", description="Reject a pending shared-playlist request.")
    async def playlist_reject(self, interaction: discord.Interaction) -> None:
        self._share_requests.pop((interaction.guild.id, interaction.user.id), None)
        await interaction.response.send_message("Music share request rejected.", ephemeral=True)

    @app_commands.command(name="loop", description="Loop the current song, the whole queue, or turn looping off.")
    @app_commands.describe(mode="What to loop.")
    @app_commands.choices(mode=[
        app_commands.Choice(name="off", value="off"),
        app_commands.Choice(name="track (repeat this song)", value="track"),
        app_commands.Choice(name="queue (repeat the whole queue)", value="queue"),
    ])
    @app_commands.guild_only()
    async def loop(self, interaction: discord.Interaction, mode: app_commands.Choice[str]) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        self._state(interaction.guild.id).loop_mode = mode.value
        label = {"off": "off", "track": "🔂 repeating this song", "queue": "🔁 repeating the whole queue"}[mode.value]
        await interaction.response.send_message(f"loop: **{label}**.")

    @app_commands.command(name="shuffle", description="Shuffle the songs waiting in the queue.")
    @app_commands.guild_only()
    async def shuffle(self, interaction: discord.Interaction) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        import random
        state = self._state(interaction.guild.id)
        if len(state.queue) < 2:
            await interaction.response.send_message("not enough songs in the queue to shuffle.", ephemeral=True)
            return
        items = list(state.queue)
        random.shuffle(items)
        state.queue = collections.deque(items)
        await interaction.response.send_message(f"🔀 shuffled **{len(items)}** queued songs.")

    @app_commands.command(name="remove", description="Remove a song from the queue by its position.")
    @app_commands.describe(position="The number shown in /queue.")
    @app_commands.guild_only()
    async def remove(self, interaction: discord.Interaction, position: int) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        state = self._state(interaction.guild.id)
        if position < 1 or position > len(state.queue):
            await interaction.response.send_message("no song at that position — check `/queue`.", ephemeral=True)
            return
        items = list(state.queue)
        gone = items.pop(position - 1)
        state.queue = collections.deque(items)
        await interaction.response.send_message(f"🗑️ removed **{gone.title}** from the queue.")

    @app_commands.command(name="clearqueue", description="Clear the queue (keeps the current song playing).")
    @app_commands.guild_only()
    async def clear(self, interaction: discord.Interaction) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        state = self._state(interaction.guild.id)
        n = len(state.queue)
        state.queue.clear()
        await interaction.response.send_message(f"🧹 cleared **{n}** songs from the queue.")

    @app_commands.command(name="skip", description="Skip the current song.")
    @app_commands.guild_only()
    async def skip(self, interaction: discord.Interaction) -> None:
        if not self._can_control(interaction, allow_requester=True):
            await self._deny(interaction)
            return
        vc = interaction.guild.voice_client
        if vc is None or not (vc.is_playing() or vc.is_paused()):
            await interaction.response.send_message("nothing is playing.", ephemeral=True)
            return
        self._state(interaction.guild.id).skip_flag = True  # don't let a track-loop replay it
        vc.stop()  # fires the after-callback, which advances the queue
        await interaction.response.send_message("⏭️ skipped.")

    @app_commands.command(name="restartmusic", description="Restart the current song from the beginning.")
    @app_commands.guild_only()
    async def restartmusic(self, interaction: discord.Interaction) -> None:
        if not self._can_control(interaction, allow_requester=True):
            await self._deny(interaction)
            return
        state = self._state(interaction.guild.id)
        vc = interaction.guild.voice_client
        if vc is None or state.current is None or not (vc.is_playing() or vc.is_paused()):
            await interaction.response.send_message("nothing is playing.", ephemeral=True)
            return
        state.queue.appendleft(state.current)
        state.skip_flag = True
        vc.stop()
        await interaction.response.send_message("restarting the current song.")

    @app_commands.command(name="pause", description="Pause playback.")
    @app_commands.guild_only()
    async def pause(self, interaction: discord.Interaction) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        vc = interaction.guild.voice_client
        if vc is None or not vc.is_playing():
            await interaction.response.send_message("nothing is playing.", ephemeral=True)
            return
        vc.pause()
        await interaction.response.send_message("⏸️ paused. use `/resume` to keep going.")

    @app_commands.command(name="resume", description="Resume a paused song.")
    @app_commands.guild_only()
    async def resume(self, interaction: discord.Interaction) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        vc = interaction.guild.voice_client
        if vc is None or not vc.is_paused():
            await interaction.response.send_message("nothing is paused.", ephemeral=True)
            return
        vc.resume()
        await interaction.response.send_message("▶️ resumed.")

    @app_commands.command(name="volume", description="Set playback volume (0-200%).")
    @app_commands.describe(percent="Volume percent, 0-200. Default 100.")
    @app_commands.guild_only()
    async def volume(self, interaction: discord.Interaction, percent: int) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        percent = max(0, min(percent, 200))
        state = self._state(interaction.guild.id)
        state.volume = percent / 100
        vc = interaction.guild.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = state.volume
        await interaction.response.send_message(f"🔊 volume set to **{percent}%**.")

    @app_commands.command(name="nowplaying", description="Show the current song.")
    @app_commands.guild_only()
    async def nowplaying(self, interaction: discord.Interaction) -> None:
        state = self._state(interaction.guild.id)
        if state.current is None:
            await interaction.response.send_message("nothing is playing.", ephemeral=True)
            return
        await interaction.response.send_message(embed=self._now_playing_embed(state.current))

    @app_commands.command(name="queue", description="Show the song queue.")
    @app_commands.guild_only()
    async def queue(self, interaction: discord.Interaction) -> None:
        state = self._state(interaction.guild.id)
        if state.current is None and not state.queue:
            await interaction.response.send_message("the queue is empty. use `/play`.", ephemeral=True)
            return
        lines = []
        if state.current is not None:
            lines.append(f"**now:** {state.current.title} ({music.fmt_duration(state.current.duration)})")
        for i, t in enumerate(list(state.queue)[:15], 1):
            lines.append(f"**{i}.** {t.title} ({music.fmt_duration(t.duration)}) — {t.requester}")
        extra = len(state.queue) - 15
        if extra > 0:
            lines.append(f"…and **{extra}** more")
        embed = discord.Embed(title="🎶 queue", description="\n".join(lines),
                              color=discord.Color.purple())
        if state.loop_mode != "off":
            embed.set_footer(text=f"loop: {'this song' if state.loop_mode == 'track' else 'whole queue'}")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="stop", description="Stop the music, clear the queue, and leave the channel.")
    @app_commands.guild_only()
    async def stop(self, interaction: discord.Interaction) -> None:
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        await interaction.response.defer()
        state = self._state(interaction.guild.id)
        state.queue.clear()
        state.current = None
        state.fail_streak = 0
        state.announced_url = ""
        state.stay = False   # stop overrides 24/7 — we're actually leaving
        state.home_channel_id = None
        await self._save_247(interaction.guild, None)
        vc = interaction.guild.voice_client
        if vc is not None:
            try:
                if vc.is_playing() or vc.is_paused():
                    vc.stop()
                await asyncio.wait_for(vc.disconnect(force=True), timeout=15)
            except (discord.HTTPException, asyncio.TimeoutError):
                pass
            await interaction.followup.send("⏹️ stopped and left the channel.")
        else:
            await interaction.followup.send("i'm not in a voice channel.")

    @app_commands.command(name="247", description="24/7 mode: keep the bot in the voice channel and rejoin after restarts.")
    @app_commands.describe(on="True to stay 24/7, False to turn it off.")
    @app_commands.guild_only()
    async def stay247(self, interaction: discord.Interaction, on: bool) -> None:
        if not config.MUSIC_247_ALLOWED:
            await interaction.response.send_message("24/7 mode is disabled on this server.", ephemeral=True)
            return
        if not self._can_control(interaction):
            await self._deny(interaction)
            return
        # Connecting + the store write can take >3s — defer so we never miss the ack.
        await interaction.response.defer(thinking=True)
        state = self._state(interaction.guild.id)
        if on:
            vc, err = await self._connect(interaction)
            if err:
                await interaction.followup.send(f"❌ {err}")
                return
            state.stay = True
            state.home_channel_id = vc.channel.id
            await self._save_247(interaction.guild, vc.channel.id)
            await interaction.followup.send(
                f"📌 **24/7 on** — I'll stay in **{vc.channel.name}** and rejoin if I restart or get dropped.")
        else:
            state.stay = False
            state.home_channel_id = None
            await self._save_247(interaction.guild, None)
            await interaction.followup.send(
                "📌 **24/7 off** — I'll leave when the music stops or the channel empties.")

    # ── 24/7 persistence + auto-rejoin ───────────────────────────────────
    async def _save_247(self, guild: discord.Guild, channel_id: int | None) -> None:
        try:
            s = await store.get_store(guild)
            await s.set(_NS_247, {"channel_id": channel_id} if channel_id else {})
        except Exception:  # noqa: BLE001 — persistence is best-effort
            log.exception("failed to persist 24/7 state")

    async def _disable_247(self, guild: discord.Guild, reason: str) -> None:
        state = self._state(guild.id)
        state.stay = False
        state.home_channel_id = None
        self._rejoin_hist.pop(guild.id, None)
        await self._save_247(guild, None)
        log.warning("24/7 disabled in %s: %s", guild.id, reason)

    async def leave_and_reset(self, guild: discord.Guild) -> None:
        """Public: a DELIBERATE leave. Turn 24/7 off (so we don't rejoin), clear the
        queue, and disconnect. Called by /vc leave so 'leave' always means leave."""
        state = self._state(guild.id)
        state.stay = False
        state.home_channel_id = None
        state.queue.clear()
        state.current = None
        state.fail_streak = 0
        state.announced_url = ""
        state.loop_mode = "off"
        state.fail_streak = 0
        state.announced_url = ""
        self._rejoin_hist.pop(guild.id, None)
        await self._save_247(guild, None)
        vc = guild.voice_client
        if vc is not None:
            try:
                if vc.is_playing() or vc.is_paused():
                    vc.stop()
                await asyncio.wait_for(vc.disconnect(force=True), timeout=15)
            except (discord.HTTPException, asyncio.TimeoutError):
                pass

    async def _rejoin(self, guild: discord.Guild) -> None:
        """Reconnect to the saved 24/7 channel, with loop protection."""
        import time
        state = self._state(guild.id)
        cid = state.home_channel_id
        if not state.stay or not cid:
            return
        vc = guild.voice_client
        # Already where we should be → nothing to do (prevents needless churn).
        if vc is not None and vc.channel is not None and vc.channel.id == cid:
            return

        channel = guild.get_channel(cid)
        if not isinstance(channel, discord.VoiceChannel):
            await self._disable_247(guild, "saved channel is gone")
            return
        # No Connect permission is the classic cause of a join/leave loop — bail out.
        if not channel.permissions_for(guild.me).connect:
            await self._disable_247(guild, f"missing Connect in #{channel.name}")
            return

        # Loop guard: too many attempts in the window → it's flapping, give up.
        now = time.time()
        hist = [t for t in self._rejoin_hist.get(guild.id, []) if now - t < _REJOIN_WINDOW]
        if len(hist) >= _REJOIN_MAX:
            await self._disable_247(guild, "rejoin loop detected (bad perms or stale voice session)")
            return
        hist.append(now)
        self._rejoin_hist[guild.id] = hist

        try:
            if vc is None:
                await channel.connect(timeout=20.0, reconnect=True)
            else:
                await asyncio.wait_for(vc.move_to(channel), timeout=20)
        except (discord.ClientException, discord.HTTPException, asyncio.TimeoutError) as exc:
            log.info("24/7 rejoin failed in %s: %s", guild.id, exc)
            return
        # Back in the channel — pick the music back up where it dropped.
        if state.queue:
            track = await self._start_next(guild)
            if track is not None:
                await self._announce(guild, track)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Restore 24/7 sessions after a (re)start — once per process."""
        if self._restored:
            return
        self._restored = True
        for guild in self.bot.guilds:
            try:
                s = await store.get_store(guild)
                cid = (s.get(_NS_247, {}) or {}).get("channel_id")
            except Exception:  # noqa: BLE001
                cid = None
            if cid:
                state = self._state(guild.id)
                state.stay = True
                state.home_channel_id = int(cid)
                await self._rejoin(guild)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState) -> None:
        if member.guild is None:
            return
        state = self._state(member.guild.id)

        # The bot itself was disconnected (kicked, dragged out, network drop).
        if member.id == self.bot.user.id:
            if state.stay and before.channel is not None and after.channel is None:
                await asyncio.sleep(2)  # let Discord settle
                # Only rejoin if we're genuinely disconnected — not mid internal reconnect.
                if member.guild.voice_client is None:
                    await self._rejoin(member.guild)
            return

        vc = member.guild.voice_client
        if vc is None:
            return
        # Everyone else left the bot's channel.
        humans = [m for m in vc.channel.members if not m.bot]
        if not humans and not state.stay:   # 24/7 mode keeps her parked
            state.queue.clear()
            state.current = None
            try:
                await vc.disconnect(force=True)
            except discord.HTTPException:
                pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MusicCog(bot))
