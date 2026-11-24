"""Run event transport on Redis Streams.

Every run has a stream ``run:{id}:events``. The executor (API process for
inline runs, worker for queued runs) appends typed events; the SSE endpoint
reads them. A stream gives both things the UI needs from one primitive:

* live fan out across processes (publish / subscribe), and
* replay from any position, which is exactly SSE ``Last-Event-ID`` resume.

Streams are capped and expire after ``RUN_EVENT_TTL_SECONDS``. They are a
delivery channel only; the durable record of a run is in Postgres.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from agentic_core.kv import KeyValueStore
from agentic_schemas.events import RunEvent

START = "0-0"


@dataclass(frozen=True, slots=True)
class StoredEvent:
    id: str
    type: str
    data: str  # the event as JSON, exactly as published


class RunEventBus:
    """Implements ``agentic_runtime.state.EventSink`` on a key value store."""

    def __init__(self, kv: KeyValueStore, *, ttl: int, maxlen: int = 20_000) -> None:
        self._kv = kv
        self._ttl = ttl
        self._maxlen = maxlen

    @staticmethod
    def stream(run_id: UUID) -> str:
        return f"run:{run_id}:events"

    async def emit(self, event: RunEvent) -> None:
        await self._kv.stream_add(
            self.stream(event.run_id),
            {"type": event.type, "data": event.model_dump_json()},
            maxlen=self._maxlen,
            ttl=self._ttl,
        )

    async def read(
        self, run_id: UUID, last_id: str = START, *, block_ms: int = 0, count: int = 200
    ) -> list[StoredEvent]:
        entries = await self._kv.stream_read(
            self.stream(run_id), last_id, block_ms=block_ms, count=count
        )
        return [
            StoredEvent(id=entry_id, type=fields["type"], data=fields["data"])
            for entry_id, fields in entries
        ]
