"""Resilient access to a logical model: timeout, retry with backoff, fallback.

A :class:`ModelRoute` is what the rest of the runtime talks to. It owns a
fallback chain of ``(provider, model id)`` targets resolved from settings and
applies the same resilience policy to every provider.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass

from agentic_core.logging import get_logger
from agentic_runtime.errors import ProviderError
from agentic_runtime.llm.base import LLMProvider
from agentic_runtime.llm.types import (
    ChatRequest,
    ChatResponse,
    EmbeddingResponse,
    ResponseDone,
    StreamEvent,
    Usage,
)
from agentic_runtime.tracing import genai_span, record_model_call

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_retries: int = 3
    base_delay: float = 0.5
    max_delay: float = 20.0

    def delay(self, attempt: int, retry_after: float | None, rng: Callable[[], float]) -> float:
        """Exponential backoff with full jitter; honours the server's ``Retry-After``."""
        if retry_after is not None:
            return min(retry_after, self.max_delay)
        ceiling: float = min(self.max_delay, self.base_delay * (2**attempt))
        return rng() * ceiling


@dataclass(frozen=True, slots=True)
class ModelTarget:
    provider: LLMProvider
    model: str


class ModelRoute:
    def __init__(
        self,
        logical: str,
        targets: Sequence[ModelTarget],
        *,
        retry: RetryPolicy | None = None,
        timeout: float = 120.0,
        cost: Callable[[str, Usage], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        if not targets:
            raise ValueError(f"model route {logical!r} has no targets")
        self.logical = logical
        self.targets = list(targets)
        self._retry = retry or RetryPolicy()
        self._timeout = timeout
        self._cost = cost or (lambda _model, _usage: 0.0)
        self._sleep = sleep
        self._rng = rng

    @property
    def primary(self) -> ModelTarget:
        return self.targets[0]

    def cost(self, model: str, usage: Usage) -> float:
        return self._cost(model, usage)

    # ------------------------------------------------------------------ chat
    async def complete(self, request: ChatRequest) -> ChatResponse:
        async def call(target: ModelTarget) -> ChatResponse:
            bound = request.model_copy(update={"model": target.model})
            with genai_span("chat", target.model, attributes=_attributes(target)) as span:
                started = time.perf_counter()
                async with asyncio.timeout(self._timeout):
                    response = await target.provider.complete(bound)
                _record(
                    span,
                    "chat",
                    target,
                    response.model,
                    response.usage,
                    response.finish_reason,
                    started,
                )
                return response

        return await self._with_resilience(call)

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Stream from the first target that produces output.

        Retries and fallbacks apply until the first event arrives; after that a
        failure is surfaced, because a partial answer cannot be replayed.
        """
        last_error: ProviderError | None = None
        for target in self.targets:
            for attempt in range(self._retry.max_retries + 1):
                started_output = False
                bound = request.model_copy(update={"model": target.model})
                try:
                    with genai_span("chat", target.model, attributes=_attributes(target)) as span:
                        started = time.perf_counter()
                        iterator = target.provider.stream(bound).__aiter__()
                        while True:
                            try:
                                async with asyncio.timeout(self._timeout):
                                    event = await anext(iterator)
                            except StopAsyncIteration:
                                break
                            started_output = True
                            if isinstance(event, ResponseDone):
                                done = event.response
                                _record(
                                    span,
                                    "chat",
                                    target,
                                    done.model,
                                    done.usage,
                                    done.finish_reason,
                                    started,
                                )
                            yield event
                        return
                except (ProviderError, TimeoutError) as exc:
                    error = _as_provider_error(exc, target)
                    if started_output:
                        raise error from exc
                    last_error = error
                    if not error.retryable or attempt >= self._retry.max_retries:
                        break
                    await self._backoff(target, attempt, error)
            if last_error is not None:
                log.warning("model_target_failed", **_log_fields(target, last_error))
        assert last_error is not None
        raise last_error

    # ------------------------------------------------------------ embeddings
    async def embed(
        self, texts: Sequence[str], *, dimensions: int | None = None
    ) -> EmbeddingResponse:
        async def call(target: ModelTarget) -> EmbeddingResponse:
            with genai_span("embeddings", target.model, attributes=_attributes(target)) as span:
                started = time.perf_counter()
                async with asyncio.timeout(self._timeout):
                    response = await target.provider.embed(
                        target.model, texts, dimensions=dimensions
                    )
                _record(span, "embeddings", target, response.model, response.usage, None, started)
                return response

        return await self._with_resilience(call)

    async def count_tokens(self, request: ChatRequest) -> int:
        target = self.primary
        return await target.provider.count_tokens(
            request.model_copy(update={"model": target.model})
        )

    # -------------------------------------------------------------- plumbing
    async def _with_resilience[T](self, call: Callable[[ModelTarget], Awaitable[T]]) -> T:
        last_error: ProviderError | None = None
        for target in self.targets:
            for attempt in range(self._retry.max_retries + 1):
                try:
                    return await call(target)
                except (ProviderError, TimeoutError) as exc:
                    last_error = _as_provider_error(exc, target)
                    if not last_error.retryable or attempt >= self._retry.max_retries:
                        break
                    await self._backoff(target, attempt, last_error)
            if last_error is not None:
                log.warning("model_target_failed", **_log_fields(target, last_error))
        assert last_error is not None
        raise last_error

    async def _backoff(self, target: ModelTarget, attempt: int, error: ProviderError) -> None:
        delay = self._retry.delay(attempt, error.retry_after, self._rng)
        log.info(
            "model_call_retry",
            attempt=attempt + 1,
            delay=round(delay, 3),
            **_log_fields(target, error),
        )
        await self._sleep(delay)


def _attributes(target: ModelTarget) -> dict[str, str]:
    return {"gen_ai.provider.name": target.provider.name, "gen_ai.request.model": target.model}


def _log_fields(target: ModelTarget, error: ProviderError) -> dict[str, object]:
    return {
        "provider": target.provider.name,
        "model": target.model,
        "error": error.detail,
        "retryable": error.retryable,
    }


def _as_provider_error(exc: ProviderError | TimeoutError, target: ModelTarget) -> ProviderError:
    if isinstance(exc, ProviderError):
        return exc
    return ProviderError("model call timed out", provider=target.provider.name, retryable=True)


def _record(
    span: object,
    operation: str,
    target: ModelTarget,
    response_model: str,
    usage: Usage,
    finish_reason: str | None,
    started: float,
) -> None:
    from opentelemetry.trace import Span

    assert isinstance(span, Span)
    record_model_call(
        span,
        operation=operation,
        provider=target.provider.name,
        request_model=target.model,
        response_model=response_model or target.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        finish_reason=finish_reason,
        duration_seconds=time.perf_counter() - started,
    )
