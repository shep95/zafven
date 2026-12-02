"""Small reliability helpers shared by the cogs.

  • guarded — wrap a `tasks.loop` body so one bad iteration is logged and the loop
    keeps running. (discord.py stops a loop for good on any unhandled exception,
    which silently kills features like the daily post or the XP flush.)
  • spawn — start a background task and keep a strong reference to it. asyncio only
    holds weak references, so an un-referenced task can be garbage-collected mid-run.
"""
from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Coroutine

log = logging.getLogger("zafven.resilience")

_background: set[asyncio.Task] = set()


def guarded(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the loop must survive a bad iteration
            log.exception("background loop %s failed this round; it will run again", fn.__qualname__)
            return None
    return wrapper


def spawn(coro: Coroutine, *, name: str | None = None) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(coro, name=name)
    _background.add(task)
    task.add_done_callback(_finished)
    return task


def _finished(task: asyncio.Task) -> None:
    _background.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.error("background task %s crashed", task.get_name(), exc_info=task.exception())
