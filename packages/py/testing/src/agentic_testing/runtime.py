"""Helpers for testing agents and the runtime in memory, against FakeProvider.

Useful for any package that defines agents or tools: build a :class:`Harness`,
script the model with :func:`say` and :func:`call`, run, and assert on the
store and the emitted events.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from agentic_runtime.agent import AgentDefinition, RunLimits
from agentic_runtime.guardrails import GuardrailPipeline
from agentic_runtime.llm.base import LLMProvider
from agentic_runtime.llm.fake import FakeProvider, ScriptItem
from agentic_runtime.llm.route import ModelRoute, ModelTarget, RetryPolicy
from agentic_runtime.llm.types import ChatResponse, ToolCallRequest, Usage
from agentic_runtime.loop import AgentRunner, RunOutcome
from agentic_runtime.memory import MemoryStrategy
from agentic_runtime.memory_store import InMemoryRunStore
from agentic_runtime.prompts import PromptTemplate
from agentic_runtime.state import ListEventSink
from agentic_runtime.tools.base import Tool, ToolContext, ToolRegistry, tool


class Crash(BaseException):
    """Simulates the process dying: not an Exception, so nothing handles it."""


def say(text: str, **usage: int) -> ChatResponse:
    return ChatResponse(content=text, usage=Usage(**usage))


def call(name: str, call_id: str = "c1", /, **arguments: Any) -> ChatResponse:
    return ChatResponse(
        tool_calls=[ToolCallRequest(id=call_id, name=name, arguments=arguments)],
        finish_reason="tool_calls",
    )


async def no_sleep(_seconds: float) -> None:
    return None


def route_of(*providers: LLMProvider, max_retries: int = 0, timeout: float = 5.0) -> ModelRoute:
    return ModelRoute(
        "default",
        [ModelTarget(provider, f"{provider.name}-model") for provider in providers],
        retry=RetryPolicy(max_retries=max_retries),
        timeout=timeout,
        cost=lambda _model, usage: (usage.input_tokens + usage.output_tokens) / 1000,
        sleep=no_sleep,
        rng=lambda: 0.5,
    )


class Answer(BaseModel):
    answer: str
    confidence: float


class Harness:
    """Builds runners that share one store, so a 'restart' is just a new runner."""

    def __init__(
        self,
        script: Sequence[ScriptItem] | None = None,
        *,
        agent: AgentDefinition | None = None,
        tools: Sequence[Tool] | None = None,
        limits: RunLimits | None = None,
        guardrails: GuardrailPipeline | None = None,
        memory: MemoryStrategy | None = None,
        providers: Sequence[LLMProvider] | None = None,
        permissions: Sequence[str] = (),
        max_retries: int = 0,
    ) -> None:
        self.executed: list[str] = []
        self.provider = FakeProvider(script)
        self.store = InMemoryRunStore()
        self.events = ListEventSink()
        self.tools = ToolRegistry(tools if tools is not None else self._default_tools())
        self.agent = agent or make_agent(tools=tuple(t.name for t in self.tools.all()))
        self.limits = limits or RunLimits(max_steps=8, max_tokens=1_000_000, max_cost_usd=1000)
        self.guardrails = guardrails
        self.memory = memory
        self.route = route_of(*(providers or [self.provider]), max_retries=max_retries)
        self.permissions = frozenset(permissions)

    def _default_tools(self) -> list[Tool]:
        executed = self.executed

        @tool
        async def echo(text: str) -> str:
            """Echo the text back."""
            executed.append(f"echo:{text}")
            return f"echo:{text}"

        @tool(requires_approval=True, idempotent=False)
        async def danger(target: str) -> str:
            """Do something irreversible to the target."""
            executed.append(f"danger:{target}")
            return f"done:{target}"

        return [echo, danger]

    def runner(self) -> AgentRunner:
        return AgentRunner(
            agent=self.agent,
            model=self.route,
            tools=self.tools,
            store=self.store,
            events=self.events,
            limits=self.limits,
            guardrails=self.guardrails,
            memory=self.memory,
            tool_context=ToolContext(permissions=self.permissions),
            tool_timeout=2.0,
        )

    def start(self, text: str = "hello", **kwargs: Any) -> UUID:
        return self.store.create_run(text, system_prompt="You are a test agent.", **kwargs)

    async def run(self, text: str = "hello") -> tuple[UUID, RunOutcome]:
        run_id = self.start(text)
        return run_id, await self.runner().run(run_id)

    async def resume(self, run_id: UUID) -> RunOutcome:
        return await self.runner().run(run_id)


def make_agent(**overrides: Any) -> AgentDefinition:
    values: dict[str, Any] = {
        "slug": "test-agent",
        "name": "Test agent",
        "description": "An agent for tests.",
        "prompt": PromptTemplate(name="test", template="You are a test agent."),
        "tools": ("echo", "danger"),
    }
    return AgentDefinition(**(values | overrides))
