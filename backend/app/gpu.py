"""GPU scheduler.

The story model (~15 GB with Orion at 120K) and the image pipeline (~14 GB
peak) can't share a 16 GB card. Text work (story replies, memory jobs) is
"shared" — several may run (Ollama serialises them itself). Image work is
"exclusive": it waits for text work to drain, blocks new text work, frees
the LLM's VRAM, renders, then frees ComfyUI's VRAM.

Writers get priority so an image request isn't starved by a stream of
background memory jobs; a story reply requested during an image waits and
the UI is told why."""

import asyncio
import time
from contextlib import asynccontextmanager


class GpuScheduler:
    def __init__(self) -> None:
        self._cond_obj: asyncio.Condition | None = None
        self._loop = None
        self._readers = 0
        self._writer = False
        self._writers_waiting = 0
        self.exclusive_label = ""  # what the exclusive holder is doing (for status messages)

    @property
    def _cond(self) -> asyncio.Condition:
        # Bind to the running loop (a restarted server / test client gets a fresh one).
        loop = asyncio.get_running_loop()
        if self._cond_obj is None or self._loop is not loop:
            self._cond_obj, self._loop = asyncio.Condition(), loop
            self._readers, self._writer, self._writers_waiting = 0, False, 0
        return self._cond_obj

    # Interactive (player-facing) text work: story turns and Ask. Background
    # memory calls wait for these to finish before sending the next request,
    # so the model server does not queue a 10K-token memory prompt ahead of
    # the player's turn. Bounded so deferred memory work always completes.
    _interactive = 0
    last_interactive = 0.0
    _idle: asyncio.Event | None = None

    def _idle_event(self) -> asyncio.Event:
        if self._idle is None or getattr(self, "_idle_loop", None) is not asyncio.get_running_loop():
            self._idle, self._idle_loop = asyncio.Event(), asyncio.get_running_loop()
            self._interactive = 0
            self._idle.set()
        return self._idle

    @property
    def interactive_busy(self) -> bool:
        return self._interactive > 0

    @asynccontextmanager
    async def interactive(self):
        idle = self._idle_event()
        self._interactive += 1
        idle.clear()
        try:
            yield
        finally:
            self.last_interactive = time.monotonic()
            self._interactive = max(0, self._interactive - 1)
            if self._interactive == 0:
                idle.set()

    async def wait_interactive_idle(self, limit: float = 180.0) -> bool:
        """True if no interactive work is running (waits up to `limit` s)."""
        idle = self._idle_event()
        if idle.is_set():
            return True
        try:
            await asyncio.wait_for(idle.wait(), limit)
            return True
        except asyncio.TimeoutError:
            return False

    @property
    def busy_exclusive(self) -> bool:
        return self._writer or self._writers_waiting > 0

    @asynccontextmanager
    async def text(self):
        async with self._cond:
            await self._cond.wait_for(lambda: not self._writer and self._writers_waiting == 0)
            self._readers += 1
        try:
            yield
        finally:
            async with self._cond:
                self._readers -= 1
                self._cond.notify_all()

    @asynccontextmanager
    async def exclusive(self, label: str = "image generation"):
        async with self._cond:
            self._writers_waiting += 1
            try:
                await self._cond.wait_for(lambda: not self._writer and self._readers == 0)
            finally:
                self._writers_waiting -= 1
                # Cancellation changes the reader admission predicate too.
                # Wake readers even when no lease was acquired/released.
                self._cond.notify_all()
            self._writer = True
            self.exclusive_label = label
        try:
            yield
        finally:
            async with self._cond:
                self._writer = False
                self.exclusive_label = ""
                self._cond.notify_all()

    def status(self) -> dict:
        return {"text_jobs": self._readers, "exclusive": self._writer, "exclusive_waiting": self._writers_waiting,
                "label": self.exclusive_label}


gpu = GpuScheduler()
