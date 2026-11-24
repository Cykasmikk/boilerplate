"""Fixed window rate limiting on the key value store (Redis in production)."""

from __future__ import annotations

import time

from agentic_core.errors import RateLimitedError
from agentic_core.kv import KeyValueStore


class RateLimiter:
    def __init__(self, kv: KeyValueStore, *, enabled: bool = True) -> None:
        self._kv = kv
        self._enabled = enabled

    async def check(self, scope: str, identity: str, *, limit: int, window: int = 60) -> None:
        """Count one hit. Raises :class:`RateLimitedError` once ``limit`` is exceeded.

        One atomic ``INCR`` per check; counters expire with their window, so
        there is nothing to clean up.
        """
        if not self._enabled:
            return
        now = time.time()
        bucket = int(now // window)
        count = await self._kv.incr_window(f"rl:{scope}:{identity}:{bucket}", window)
        if count > limit:
            retry_after = max(1, window - int(now % window))
            raise RateLimitedError(
                f"rate limit of {limit} per {window}s exceeded for {scope}", retry_after=retry_after
            )
