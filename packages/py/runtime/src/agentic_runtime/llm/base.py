"""The provider contract every model backend implements."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from typing import Protocol, runtime_checkable

from agentic_runtime.errors import ProviderError
from agentic_runtime.llm.types import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    EmbeddingResponse,
    ResponseDone,
    StreamEvent,
    TextDelta,
)


@runtime_checkable
class LLMProvider(Protocol):
    """A model backend.

    Implementations translate the neutral types in ``llm.types`` to one vendor
    API and raise :class:`ProviderError` (with ``retryable`` set correctly) for
    every failure. Retries, timeouts and fallbacks are *not* their concern;
    ``ModelRoute`` adds those uniformly.
    """

    name: str

    async def complete(self, request: ChatRequest) -> ChatResponse: ...

    def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Yield text deltas, then exactly one :class:`ResponseDone`."""
        ...

    async def embed(
        self, model: str, texts: Sequence[str], *, dimensions: int | None = None
    ) -> EmbeddingResponse: ...

    async def count_tokens(self, request: ChatRequest) -> int: ...

    async def aclose(self) -> None: ...


def estimate_tokens(text: str) -> int:
    """Provider independent estimate (about four characters per token)."""
    return max(1, (len(text) + 3) // 4) if text else 0


def estimate_message_tokens(messages: Sequence[ChatMessage]) -> int:
    total = 0
    for message in messages:
        total += estimate_tokens(message.content) + 4
        for call in message.tool_calls:
            total += estimate_tokens(call.name) + estimate_tokens(json.dumps(call.arguments))
    return total


class BaseProvider:
    """Shared defaults. Subclasses implement at least one of complete/stream."""

    name = "base"

    async def complete(self, request: ChatRequest) -> ChatResponse:
        async for event in self.stream(request):
            if isinstance(event, ResponseDone):
                return event.response
        raise ProviderError("stream ended without a final response", provider=self.name)

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        response = await self.complete(request)
        if response.content:
            yield TextDelta(text=response.content)
        yield ResponseDone(response=response)

    async def embed(
        self, model: str, texts: Sequence[str], *, dimensions: int | None = None
    ) -> EmbeddingResponse:
        raise ProviderError(f"provider {self.name!r} has no embedding API", provider=self.name)

    async def count_tokens(self, request: ChatRequest) -> int:
        schema_cost = sum(
            estimate_tokens(tool.description) + estimate_tokens(json.dumps(tool.input_schema))
            for tool in request.tools
        )
        return estimate_message_tokens(request.messages) + schema_cost

    async def aclose(self) -> None:
        return None
