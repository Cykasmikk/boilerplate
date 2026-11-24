"""Adapter interface for other agent frameworks.

The built in loop (:class:`agentic_runtime.loop.AgentRunner`) is the ``native``
engine. To run an agent on LangGraph, PydanticAI, the OpenAI Agents SDK or
anything else, implement :class:`AgentEngine` and register a factory under a
name, then set ``engine="that-name"`` on the :class:`AgentDefinition`.

An engine receives an :class:`EngineContext` with everything the platform
provides. The contract it must honour so the rest of the platform keeps
working (streaming UI, approvals, tracing, usage, resume):

1. Persist through ``context.store`` using the ``commit_*`` methods, one call
   per step, so runs stay auditable and resumable.
2. Emit progress through ``context.events`` using the typed events in
   ``agentic_schemas.events``.
3. Call models through ``context.model`` (retries, fallbacks, cost, spans) and
   tools through ``agentic_runtime.tools.run_tool`` (permissions, timeouts).
4. Respect ``context.limits`` and ``store.cancel_requested``.
5. Return a :class:`RunOutcome`; never raise for expected failures.

docs/guides/extending.md walks through a complete adapter.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from agentic_core.errors import ConfigurationError
from agentic_runtime.agent import AgentDefinition, RunLimits
from agentic_runtime.guardrails import GuardrailPipeline
from agentic_runtime.llm.route import ModelRoute
from agentic_runtime.loop import AgentRunner, RunOutcome
from agentic_runtime.memory import MemoryStrategy
from agentic_runtime.state import EventSink, RunStore
from agentic_runtime.tools.base import ToolContext, ToolRegistry


class AgentEngine(Protocol):
    async def run(self, run_id: UUID) -> RunOutcome: ...


@dataclass(frozen=True, slots=True)
class EngineContext:
    agent: AgentDefinition
    model: ModelRoute
    tools: ToolRegistry
    store: RunStore
    events: EventSink
    limits: RunLimits
    tool_context: ToolContext
    guardrails: GuardrailPipeline
    memory: MemoryStrategy
    tool_timeout: float
    max_output_tokens: int


EngineFactory = Callable[[EngineContext], AgentEngine]


def _native(context: EngineContext) -> AgentEngine:
    return AgentRunner(
        agent=context.agent,
        model=context.model,
        tools=context.tools,
        store=context.store,
        events=context.events,
        limits=context.limits,
        tool_context=context.tool_context,
        guardrails=context.guardrails,
        memory=context.memory,
        tool_timeout=context.tool_timeout,
        max_output_tokens=context.max_output_tokens,
    )


class EngineRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, EngineFactory] = {"native": _native}

    def register(self, name: str, factory: EngineFactory) -> None:
        if name in self._factories:
            raise ConfigurationError(f"agent engine {name!r} is registered twice")
        self._factories[name] = factory

    def create(self, context: EngineContext) -> AgentEngine:
        factory = self._factories.get(context.agent.engine)
        if factory is None:
            raise ConfigurationError(
                f"agent {context.agent.slug!r} uses unknown engine {context.agent.engine!r}"
            )
        return factory(context)
