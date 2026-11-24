"""Key value and stream store used for sessions, rate limits, idempotency,
locks and run event streams.

:class:`KeyValueStore` is the small surface the platform needs. ``RedisStore``
is the production implementation (works with Redis and Valkey);
``MemoryStore`` is a faithful in process implementation for unit tests.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from typing import Any, Protocol, cast

from redis.asyncio import Redis

StreamEntry = tuple[str, dict[str, str]]

_INCR_WINDOW_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return current
"""
_RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


class KeyValueStore(Protocol):
    async def ping(self) -> bool: ...
    async def get(self, key: str) -> str | None: ...
    async def set(
        self, key: str, value: str, *, ttl: int | None = None, nx: bool = False
    ) -> bool: ...
    async def delete(self, *keys: str) -> int: ...
    async def expire(self, key: str, ttl: int) -> None: ...
    async def ttl(self, key: str) -> int: ...
    async def incr_window(self, key: str, ttl: int) -> int:
        """Atomically increment a counter that expires ``ttl`` seconds after creation."""
        ...

    async def release(self, key: str, token: str) -> bool:
        """Delete ``key`` only if it still holds ``token`` (safe lock release)."""
        ...

    async def stream_add(
        self, stream: str, fields: dict[str, str], *, maxlen: int = 10_000, ttl: int | None = None
    ) -> str: ...
    async def stream_read(
        self, stream: str, last_id: str = "0-0", *, block_ms: int = 0, count: int = 100
    ) -> list[StreamEntry]: ...
    async def aclose(self) -> None: ...


class RedisStore:
    def __init__(self, client: Redis) -> None:
        self._client = client

    @classmethod
    def from_url(cls, url: str) -> RedisStore:
        return cls(Redis.from_url(url, decode_responses=True, health_check_interval=30))

    @property
    def client(self) -> Redis:
        return self._client

    # redis-py types every command as "Awaitable[T] | T" because one class backs
    # both sync and async clients; the casts below pin the async variant.
    async def ping(self) -> bool:
        return bool(await cast(Any, self._client.ping()))

    async def get(self, key: str) -> str | None:
        return cast(str | None, await self._client.get(key))

    async def set(self, key: str, value: str, *, ttl: int | None = None, nx: bool = False) -> bool:
        return bool(await self._client.set(key, value, ex=ttl, nx=nx))

    async def delete(self, *keys: str) -> int:
        return int(await self._client.delete(*keys)) if keys else 0

    async def expire(self, key: str, ttl: int) -> None:
        await self._client.expire(key, ttl)

    async def ttl(self, key: str) -> int:
        return int(await self._client.ttl(key))

    async def incr_window(self, key: str, ttl: int) -> int:
        return int(await cast(Any, self._client.eval(_INCR_WINDOW_LUA, 1, key, str(ttl))))

    async def release(self, key: str, token: str) -> bool:
        return bool(await cast(Any, self._client.eval(_RELEASE_LUA, 1, key, token)))

    async def stream_add(
        self, stream: str, fields: dict[str, str], *, maxlen: int = 10_000, ttl: int | None = None
    ) -> str:
        # One round trip for append + expiry: this runs once per streamed token.
        async with self._client.pipeline(transaction=False) as pipe:
            pipe.xadd(stream, cast(Any, fields), maxlen=maxlen, approximate=True)
            if ttl is not None:
                pipe.expire(stream, ttl)
            results = await pipe.execute()
        return str(results[0])

    async def stream_read(
        self, stream: str, last_id: str = "0-0", *, block_ms: int = 0, count: int = 100
    ) -> list[StreamEntry]:
        raw = await self._client.xread(
            {stream: last_id}, count=count, block=block_ms if block_ms > 0 else None
        )
        entries: list[StreamEntry] = []
        for _name, items in cast(list[tuple[str, list[StreamEntry]]], raw or []):
            entries.extend((str(entry_id), dict(fields)) for entry_id, fields in items)
        return entries

    async def aclose(self) -> None:
        await self._client.aclose()


class MemoryStore:
    """In process :class:`KeyValueStore` with the same semantics as Redis."""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self._expires: dict[str, float] = {}
        self._streams: dict[str, list[StreamEntry]] = defaultdict(list)
        self._sequence = 0
        self._changed = asyncio.Condition()

    def _purge(self, key: str) -> None:
        deadline = self._expires.get(key)
        if deadline is not None and deadline <= time.monotonic():
            self._values.pop(key, None)
            self._streams.pop(key, None)
            self._expires.pop(key, None)

    async def ping(self) -> bool:
        return True

    async def get(self, key: str) -> str | None:
        self._purge(key)
        return self._values.get(key)

    async def set(self, key: str, value: str, *, ttl: int | None = None, nx: bool = False) -> bool:
        self._purge(key)
        if nx and key in self._values:
            return False
        self._values[key] = value
        if ttl is None:
            self._expires.pop(key, None)
        else:
            self._expires[key] = time.monotonic() + ttl
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            self._purge(key)
            existed = key in self._values or key in self._streams
            self._values.pop(key, None)
            self._streams.pop(key, None)
            self._expires.pop(key, None)
            removed += int(existed)
        return removed

    async def expire(self, key: str, ttl: int) -> None:
        if key in self._values or key in self._streams:
            self._expires[key] = time.monotonic() + ttl

    async def ttl(self, key: str) -> int:
        self._purge(key)
        if key not in self._values and key not in self._streams:
            return -2
        deadline = self._expires.get(key)
        return -1 if deadline is None else max(0, round(deadline - time.monotonic()))

    async def incr_window(self, key: str, ttl: int) -> int:
        self._purge(key)
        current = int(self._values.get(key, "0")) + 1
        self._values[key] = str(current)
        if current == 1:
            self._expires[key] = time.monotonic() + ttl
        return current

    async def release(self, key: str, token: str) -> bool:
        if await self.get(key) == token:
            await self.delete(key)
            return True
        return False

    async def stream_add(
        self, stream: str, fields: dict[str, str], *, maxlen: int = 10_000, ttl: int | None = None
    ) -> str:
        self._purge(stream)
        self._sequence += 1
        entry_id = f"{self._sequence}-0"
        entries = self._streams[stream]
        entries.append((entry_id, dict(fields)))
        del entries[:-maxlen]
        if ttl is not None:
            self._expires[stream] = time.monotonic() + ttl
        async with self._changed:
            self._changed.notify_all()
        return entry_id

    def _after(self, stream: str, last_id: str, count: int) -> list[StreamEntry]:
        self._purge(stream)
        marker = _parse_stream_id(last_id)
        newer = [e for e in self._streams.get(stream, []) if _parse_stream_id(e[0]) > marker]
        return newer[:count]

    async def stream_read(
        self, stream: str, last_id: str = "0-0", *, block_ms: int = 0, count: int = 100
    ) -> list[StreamEntry]:
        found = self._after(stream, last_id, count)
        if found or block_ms <= 0:
            return found
        deadline = time.monotonic() + block_ms / 1000
        async with self._changed:
            while not (found := self._after(stream, last_id, count)):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait_for(self._changed.wait(), timeout=remaining)
                except TimeoutError:
                    break
        return found

    async def aclose(self) -> None:
        return None


def _parse_stream_id(entry_id: str) -> tuple[int, int]:
    major, _, minor = entry_id.partition("-")
    return int(major or 0), int(minor or 0)
