"""One limiter for both HTTP transports: at most N calls at once with a bounded queue, and, on a non-local address,
a number of requests per minute for each token. What is over gets 429 with Retry-After.

SPI_MAX_CONCURRENT (16), SPI_MAX_QUEUE (64), SPI_QUEUE_SECONDS (30), SPI_RATE_PER_MINUTE (600; 0 turns it off).
"""
import collections
import contextlib
import math
import os
import time

import anyio
from starlette.responses import JSONResponse

LOCAL = ("127.0.0.1", "localhost", "::1")


class Busy(Exception):
    def __init__(self, why: str, retry_after: float):
        super().__init__(why)
        self.retry_after = max(1, math.ceil(retry_after))

    def response(self) -> JSONResponse:
        return JSONResponse({"error": str(self)}, status_code=429, headers={"Retry-After": str(self.retry_after)})


def _setting(name: str, default: int, least: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    if not raw.isdigit() or int(raw) < least:
        raise ValueError(f"{name} must be a whole number of at least {least}, not {raw!r}")
    return int(raw)


class Limiter:
    def __init__(self, host: str = "127.0.0.1", clock=time.monotonic):
        self.max_queue = _setting("SPI_MAX_QUEUE", 64, 0)
        self.wait = _setting("SPI_QUEUE_SECONDS", 30, 0)
        self.rate = 0 if host in LOCAL else _setting("SPI_RATE_PER_MINUTE", 600, 0)
        self.slots = anyio.Semaphore(_setting("SPI_MAX_CONCURRENT", 16, 1))
        self.clock, self.waiting = clock, 0
        self.seen = collections.defaultdict(collections.deque)      # token -> times of its last minute

    def count(self, token: str) -> None:
        """Count one request of an authorised token against its minute."""
        if not self.rate:
            return
        now, times = self.clock(), self.seen[token]
        while times and now - times[0] >= 60:
            times.popleft()
        if len(times) >= self.rate:
            raise Busy("too many requests in a minute", 60 - (now - times[0]))
        times.append(now)

    @contextlib.asynccontextmanager
    async def slot(self):
        """Hold one of the concurrent calls, waiting a bounded time in a bounded queue."""
        try:
            self.slots.acquire_nowait()
        except anyio.WouldBlock:
            if self.waiting >= self.max_queue:
                raise Busy("the service is busy", self.wait) from None
            self.waiting += 1
            got = False
            try:
                with anyio.move_on_after(self.wait):
                    await self.slots.acquire()
                    got = True
            finally:
                self.waiting -= 1
            if not got:
                raise Busy("the service is busy", self.wait)
        try:
            yield
        finally:
            self.slots.release()
