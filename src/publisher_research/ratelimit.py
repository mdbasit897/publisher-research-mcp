"""Per-provider request pacing shared by every process of this user.

A request reserves a start time under a short file lock, then sleeps until it. Limits are
``(max_requests, per_seconds)`` windows, e.g. PLOS allows 10 per minute and 300 per hour.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: pacing is per process only
    fcntl = None  # type: ignore[assignment]

Window = tuple[int, float]


class RateLimiter:
    def __init__(self, name: str, windows: list[Window], lock_dir: Path | None = None, exclusive: bool = False):
        self.name = name
        self._busy = lock_dir / f"{name}.busy" if exclusive and lock_dir is not None and fcntl else None
        self.windows = windows
        self._path = lock_dir / f"{name}.json" if lock_dir is not None and fcntl else None
        self._local: list[float] = []

    def _next_slot(self, starts: list[float], now: float) -> float:
        slot = now
        for count, seconds in self.windows:
            if len(starts) >= count:
                slot = max(slot, starts[-count] + seconds)
        return slot

    def _update(self, starts: list[float], delay: float | None) -> float:
        now = time.time()
        horizon = max((s for _, s in self.windows), default=0)
        # Entries far in the future can only come from a clock change; ignore them.
        starts[:] = sorted(t for t in starts if now - horizon < t < now + max(horizon, 600))
        if delay is not None:  # server asked us to back off: block every process until then
            starts.extend([now + delay] * max(c for c, _ in self.windows))
            return now + delay
        slot = self._next_slot(starts, now)
        starts.append(slot)
        return slot

    def _reserve(self, delay: float | None = None) -> float:
        if not self.windows:
            return time.time()
        if self._path is None:
            return self._update(self._local, delay)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            raw = os.read(fd, 1 << 20)
            try:
                starts = [float(t) for t in json.loads(raw or b"[]")]
            except (ValueError, TypeError):
                starts = []
            slot = self._update(starts, delay)
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, json.dumps(starts).encode())
            return slot
        finally:
            os.close(fd)  # also releases the lock

    async def acquire(self) -> float:
        wait = self._reserve() - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        return max(0.0, wait)

    @asynccontextmanager
    async def slot(self):
        """Pace one request; for ``exclusive`` providers also allow one in flight across all processes."""
        fd = None
        try:
            if self._busy is not None:
                fd = os.open(self._busy, os.O_RDWR | os.O_CREAT, 0o600)
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        await asyncio.sleep(0.05)
            await self.acquire()
            yield
        finally:
            if fd is not None:
                os.close(fd)

    def penalize(self, seconds: float) -> None:
        self._reserve(delay=min(seconds, 300.0))
