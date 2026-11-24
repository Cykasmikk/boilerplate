"""Retries, backoff, timeouts and fallback chains of ModelRoute."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence

import pytest

from agentic_runtime.errors import ProviderError
from agentic_runtime.llm.base import BaseProvider
from agentic_runtime.llm.fake import FakeProvider
from agentic_runtime.llm.route import ModelRoute, ModelTarget, RetryPolicy
from agentic_runtime.llm.types import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    EmbeddingResponse,
    ResponseDone,
    StreamEvent,
    TextDelta,
    Usage,
)
from agentic_testing.runtime import say

REQUEST = ChatRequest(messages=[ChatMessage.user("hi")])


def make_route(
    *providers: BaseProvider, max_retries: int = 2, timeout: float = 1.0
) -> tuple[ModelRoute, list[float]]:
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)

    route = ModelRoute(
        "default",
        [ModelTarget(provider, f"model-{i}") for i, provider in enumerate(providers)],
        retry=RetryPolicy(max_retries=max_retries, base_delay=1.0, max_delay=8.0),
        timeout=timeout,
        sleep=sleep,
        rng=lambda: 0.5,
        cost=lambda _model, usage: usage.input_tokens * 2.0,
    )
    return route, delays


def test_backoff_is_exponential_with_full_jitter_and_capped() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=8.0)
    assert [policy.delay(n, None, lambda: 1.0) for n in range(5)] == [1.0, 2.0, 4.0, 8.0, 8.0]
    assert policy.delay(2, None, lambda: 0.25) == 1.0
    assert policy.delay(0, None, lambda: 0.0) == 0.0


def test_retry_after_header_wins_but_is_capped() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=8.0)
    assert policy.delay(0, 3.0, lambda: 1.0) == 3.0
    assert policy.delay(0, 60.0, lambda: 1.0) == 8.0


async def test_retryable_errors_are_retried_with_backoff() -> None:
    provider = FakeProvider([say("ok")], fail_times=2)
    route, delays = make_route(provider)
    response = await route.complete(REQUEST)
    assert response.content == "ok"
    assert delays == [0.5, 1.0]
    assert provider.requests[0].model == "model-0"


async def test_non_retryable_errors_are_not_retried() -> None:
    error = ProviderError("bad request", provider="fake", retryable=False, status=400)
    provider = FakeProvider([error, say("never")])
    route, delays = make_route(provider)
    with pytest.raises(ProviderError, match="bad request"):
        await route.complete(REQUEST)
    assert delays == []


async def test_fallback_after_retries_are_exhausted() -> None:
    primary = FakeProvider(fail_times=10)
    secondary = FakeProvider([say("fallback")])
    route, delays = make_route(primary, secondary, max_retries=1)
    response = await route.complete(REQUEST)
    assert response.content == "fallback"
    assert len(primary.requests) == 2
    assert secondary.requests[0].model == "model-1"
    assert len(delays) == 1


async def test_all_targets_failing_raises_the_last_error() -> None:
    route, _ = make_route(FakeProvider(fail_times=9), FakeProvider(fail_times=9), max_retries=0)
    with pytest.raises(ProviderError):
        await route.complete(REQUEST)


class SlowProvider(BaseProvider):
    name = "slow"

    async def complete(self, request: ChatRequest) -> ChatResponse:
        await asyncio.sleep(5)
        return say("too late")


async def test_timeout_counts_as_a_retryable_failure_and_falls_back() -> None:
    route, _ = make_route(SlowProvider(), FakeProvider([say("fast")]), max_retries=0, timeout=0.05)
    assert (await route.complete(REQUEST)).content == "fast"


async def test_stream_falls_back_before_the_first_event() -> None:
    route, _ = make_route(
        FakeProvider(fail_times=5), FakeProvider([say("streamed answer")]), max_retries=0
    )
    events = [event async for event in route.stream(REQUEST)]
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["streamed ", "answer"]
    assert isinstance(events[-1], ResponseDone)


class BreaksMidStream(BaseProvider):
    name = "breaks"

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        yield TextDelta(text="partial")
        raise ProviderError("connection reset", provider=self.name, retryable=True)


async def test_stream_does_not_retry_once_output_has_started() -> None:
    backup = FakeProvider([say("should not be used")])
    route, delays = make_route(BreaksMidStream(), backup)
    seen: list[str] = []
    with pytest.raises(ProviderError, match="connection reset"):
        async for event in route.stream(REQUEST):
            if isinstance(event, TextDelta):
                seen.append(event.text)
    assert seen == ["partial"]
    assert backup.requests == []
    assert delays == []


async def test_stream_raises_when_every_target_fails() -> None:
    route, _ = make_route(FakeProvider(fail_times=5), max_retries=1)
    with pytest.raises(ProviderError):
        async for _ in route.stream(REQUEST):
            pass


async def test_embed_uses_the_chain_and_reports_cost() -> None:
    class NoEmbeddings(BaseProvider):
        name = "none"

    route, _ = make_route(NoEmbeddings(), FakeProvider(), max_retries=0)
    response = await route.embed(["alpha beta", "gamma"], dimensions=16)
    assert isinstance(response, EmbeddingResponse)
    assert len(response.vectors) == 2
    assert len(response.vectors[0]) == 16
    assert route.cost("any", Usage(input_tokens=3)) == 6.0


async def test_count_tokens_uses_the_primary_target() -> None:
    route, _ = make_route(FakeProvider())
    assert await route.count_tokens(REQUEST) > 0


def test_route_needs_at_least_one_target() -> None:
    with pytest.raises(ValueError, match="no targets"):
        ModelRoute("default", [])


async def test_base_provider_complete_requires_a_final_event() -> None:
    class NeverFinishes(BaseProvider):
        name = "never"

        async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
            yield TextDelta(text="x")

    with pytest.raises(ProviderError, match="without a final response"):
        await NeverFinishes().complete(REQUEST)


async def test_base_provider_stream_wraps_complete() -> None:
    class OnlyComplete(BaseProvider):
        name = "only"

        async def complete(self, request: ChatRequest) -> ChatResponse:
            return say("whole")

    events: Sequence[StreamEvent] = [e async for e in OnlyComplete().stream(REQUEST)]
    assert isinstance(events[0], TextDelta)
    assert isinstance(events[1], ResponseDone)
