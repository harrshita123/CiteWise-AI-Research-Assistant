"""A bounded queue for sandboxed LaTeX compilation: a fixed number run at once, a few may wait, the rest are refused.

The compiler container is limited to 384 MB, one CPU and 40 seconds; this queue bounds how many of those can exist,
so a small server is never asked to run an unbounded number of compilations.
"""
import asyncio
from contextlib import asynccontextmanager


class CompileQueueFull(Exception):
    """Too many compilations are running or waiting; the caller should retry later."""


class CompileQueue:
    def __init__(self, concurrency: int = 1, waiting: int = 2):
        self.concurrency = max(1, concurrency)
        self.waiting_limit = max(0, waiting)
        self._slots = asyncio.Semaphore(self.concurrency)
        self.running = 0
        self.waiting = 0

    @asynccontextmanager
    async def slot(self):
        if self.running >= self.concurrency and self.waiting >= self.waiting_limit:
            raise CompileQueueFull()
        self.waiting += 1
        try:
            await self._slots.acquire()
        finally:
            self.waiting -= 1
        self.running += 1
        try:
            yield
        finally:
            self.running -= 1
            self._slots.release()


def compile_queue(state, settings) -> CompileQueue:
    queue = getattr(state, "latex_compile_queue", None)
    if queue is None:
        queue = state.latex_compile_queue = CompileQueue(settings.orchestra_latex_concurrency, settings.orchestra_latex_queue)
    return queue
