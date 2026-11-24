"""Server side browser sessions.

The browser only ever holds an opaque random session id in an ``HttpOnly``
cookie; tokens never reach JavaScript. Session data lives in Redis under a
keyed hash of the id, so a dump of Redis cannot be replayed as cookies.

Sessions have a sliding idle timeout and an absolute lifetime, and carry the
CSRF token that mutating requests must echo in ``X-CSRF-Token``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel

from agentic_core.clock import utcnow
from agentic_core.kv import KeyValueStore
from agentic_core.security import generate_token, keyed_hash


class SessionData(BaseModel):
    user_id: UUID
    tenant_id: UUID
    csrf_token: str
    created_at: datetime


class SessionStore:
    def __init__(self, kv: KeyValueStore, *, secret: str, idle_ttl: int, absolute_ttl: int) -> None:
        self._kv = kv
        self._secret = secret
        self._idle_ttl = idle_ttl
        self._absolute_ttl = absolute_ttl

    def _key(self, session_id: str) -> str:
        return f"session:{keyed_hash(session_id, self._secret)}"

    async def create(self, user_id: UUID, tenant_id: UUID) -> tuple[str, SessionData]:
        session_id = generate_token(32)
        data = SessionData(
            user_id=user_id, tenant_id=tenant_id, csrf_token=generate_token(24), created_at=utcnow()
        )
        await self._kv.set(self._key(session_id), data.model_dump_json(), ttl=self._idle_ttl)
        return session_id, data

    async def get(self, session_id: str) -> SessionData | None:
        key = self._key(session_id)
        raw = await self._kv.get(key)
        if raw is None:
            return None
        data = SessionData.model_validate_json(raw)
        if utcnow() - data.created_at > timedelta(seconds=self._absolute_ttl):
            await self._kv.delete(key)
            return None
        await self._kv.expire(key, self._idle_ttl)
        return data

    async def delete(self, session_id: str) -> None:
        await self._kv.delete(self._key(session_id))
