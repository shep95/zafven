"""The quote press — renders quote cards under load without freezing the bot.

Why this exists: rendering is CPU work. On threads, Python runs one render at a time
and every other waiting /quote sits at "thinking"; it also competes with music and
the rest of the bot. The press fixes that:

  • a pool of worker PROCESSES (one per CPU core by default, QUOTE_WORKERS) — renders
    run truly in parallel and never block the bot's event loop;
  • a bounded queue — at most `workers × 2` renders are in flight; the rest wait their
    turn in order. Past QUOTE_MAX_QUEUE waiting, new requests get an honest "busy,
    try again in a minute" instead of hanging;
  • a hard timeout per render (QUOTE_TIMEOUT) — a stuck render fails cleanly;
  • a small LRU cache — the same card asked for again (e.g. many people quoting one
    message) is served instantly;
  • self-healing — if a worker process dies, the pool is rebuilt and the render is
    retried once on a thread.

Capacity is CPU-bound and honest: throughput ≈ workers ÷ render time (≈0.2 s for a
normal quote). Waiting requests stay valid for Discord's 15-minute reply window.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import multiprocessing
import multiprocessing.context
import os
import sys
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

import config
from core import quoteimg
from core.quote_images import QuoteImageError

log = logging.getLogger("zafven.quotepress")


class QuoteBusyError(QuoteImageError):
    """A retryable press failure (queue full / render timed out) — not the user's fault."""

_CACHE_SIZE = 48
_AUTO_CAP = 4          # ~80 MB per worker; 4 draw ~20 cards/s


def cpu_budget() -> int:
    """CPUs this process may really use: the cgroup quota (containers like Railway),
    else the CPU affinity mask, else os.cpu_count()."""
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="ascii") as fh:      # cgroup v2
            quota, period = fh.read().split()[:2]
            if quota != "max":
                return max(1, -(-int(quota) // int(period)))
    except (OSError, ValueError):
        pass
    try:
        with open("/sys/fs/cgroup/cpu/cpu.cfs_quota_us", encoding="ascii") as fq, \
                open("/sys/fs/cgroup/cpu/cpu.cfs_period_us", encoding="ascii") as fp:   # cgroup v1
            quota, period = int(fq.read()), int(fp.read())
            if quota > 0:
                return max(1, -(-quota // period))
    except (OSError, ValueError):
        pass
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


class _LeanProcess(multiprocessing.context.SpawnProcess):
    """A spawned worker that does NOT re-import the bot's main module.

    By default a spawned child re-runs `__main__` (bot.py), pulling discord.py and
    every cog dependency into each worker (~140 MB each). A render worker only needs
    Pillow + core.quoteimg, so the main-module hint is hidden for the instant the
    child is launched (~25 MB each instead)."""

    def start(self) -> None:
        main = sys.modules.get("__main__")
        spec = getattr(main, "__spec__", None)
        had_file = hasattr(main, "__file__")
        file = getattr(main, "__file__", None)
        try:
            if main is not None:
                main.__spec__ = None
                if had_file:
                    del main.__file__
            super().start()
        finally:
            if main is not None:
                main.__spec__ = spec
                if had_file:
                    main.__file__ = file


class _LeanContext(multiprocessing.context.SpawnContext):
    Process = _LeanProcess


def _warm() -> None:
    """Run once in each worker: load fonts, wallpapers and colour tables up front."""
    for name in quoteimg.backgrounds():
        quoteimg._grid(name)


def _job(args: tuple) -> bytes:
    return quoteimg.render_quote(*args)


class QuotePress:
    def __init__(self) -> None:
        self.workers = self._worker_count()
        self._pool: ProcessPoolExecutor | None = None
        self._slots = asyncio.Semaphore(max(1, self.workers * 2)) if self.workers else asyncio.Semaphore(2)
        self._waiting = 0
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self.rendered = 0

    @staticmethod
    def _worker_count() -> int:
        raw = getattr(config, "QUOTE_WORKERS", -1)
        if raw is None or int(raw) < 0:
            # auto: the CPUs this container may actually use, capped so a big host
            # doesn't spawn dozens of ~80 MB workers (raise QUOTE_WORKERS to go wider)
            return max(1, min(cpu_budget(), _AUTO_CAP))
        return int(raw)                      # 0 = threads only (tests / tiny hosts)

    def _executor(self) -> ProcessPoolExecutor | None:
        if self.workers <= 0:
            return None
        if self._pool is None:
            # "spawn" — never fork a process that's running an event loop + threads
            self._pool = ProcessPoolExecutor(
                max_workers=self.workers, mp_context=_LeanContext(), initializer=_warm)
        return self._pool

    @property
    def waiting(self) -> int:
        return self._waiting

    def shutdown(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    @staticmethod
    def _key(args: tuple) -> str:
        h = hashlib.sha256()
        for part in args:
            h.update(part if isinstance(part, bytes) else repr(part).encode())
            h.update(b"\x00")
        return h.hexdigest()

    async def render(self, avatar: bytes | None, text: str, name: str, handle: str = "",
                     footer: str = "", background: str | None = None, seed: int | None = None) -> bytes:
        args = (avatar, text, name, handle, footer, background, seed)
        key = self._key(args)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        if self._waiting >= max(1, int(getattr(config, "QUOTE_MAX_QUEUE", 2000))):
            raise QuoteBusyError(
                f"the quote press is slammed right now ({self._waiting} cards in line) — "
                "try again in a minute.")
        self._waiting += 1
        try:
            async with self._slots:
                png = await asyncio.wait_for(self._run(args),
                                             timeout=float(getattr(config, "QUOTE_TIMEOUT", 90)))
        except asyncio.TimeoutError as exc:
            log.warning("quote render timed out (%d waiting)", self._waiting)
            raise QuoteBusyError("that quote took too long to draw — try again.") from exc
        finally:
            self._waiting -= 1
        self.rendered += 1
        self._cache[key] = png
        if len(self._cache) > _CACHE_SIZE:
            self._cache.popitem(last=False)
        return png

    async def _run(self, args: tuple) -> bytes:
        loop = asyncio.get_running_loop()
        pool = self._executor()
        if pool is None:
            return await asyncio.to_thread(quoteimg.render_quote, *args)
        try:
            return await loop.run_in_executor(pool, _job, args)
        except BrokenProcessPool:
            log.warning("quote worker died — rebuilding the pool and retrying on a thread")
            self.shutdown()
            return await asyncio.to_thread(quoteimg.render_quote, *args)


_press: QuotePress | None = None


def press() -> QuotePress:
    global _press
    if _press is None:
        _press = QuotePress()
    return _press


def reset() -> None:
    """Drop the shared press (used by tests and on cog unload)."""
    global _press
    if _press is not None:
        _press.shutdown()
    _press = None
