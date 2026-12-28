import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager


class Preempted(Exception):
    """A background generation was stopped because the user is waiting for an answer."""


class GpuGate:
    """Allows one generation at a time. The user's requests interrupt background work."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._interactive = 0
        self._no_interactive = asyncio.Event()
        self._no_interactive.set()
        self._background: asyncio.Timeout | None = None

    @asynccontextmanager
    async def interactive(self) -> AsyncGenerator[None]:
        self._interactive += 1
        self._no_interactive.clear()
        if self._background is not None:
            self._background.reschedule(asyncio.get_running_loop().time())
        try:
            async with self._lock:
                yield
        finally:
            self._interactive -= 1
            if self._interactive == 0:
                self._no_interactive.set()

    @asynccontextmanager
    async def background(self) -> AsyncGenerator[None]:
        while True:
            await self._no_interactive.wait()
            async with self._lock:
                if self._interactive:
                    continue  # A user request arrived while this one queued for the lock.
                # A timeout without a deadline serves as a cancel scope that `interactive` ends.
                scope = asyncio.timeout(None)
                try:
                    async with scope:
                        self._background = scope
                        try:
                            yield
                        finally:
                            self._background = None
                except TimeoutError:
                    if scope.expired():
                        raise Preempted from None
                    raise
                return
