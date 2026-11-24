"""Agent definitions: declarative configuration, no behaviour."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentic_core.errors import ConfigurationError
from agentic_core.settings import LogicalModel
from agentic_runtime.prompts import PromptTemplate


class RunLimits(BaseModel):
    """Budgets enforced by the loop. A run fails cleanly when one is exceeded."""

    max_steps: int = Field(ge=1)
    max_tokens: int = Field(ge=1)
    max_cost_usd: float = Field(gt=0)

    def tightened(
        self,
        *,
        max_steps: int | None = None,
        max_tokens: int | None = None,
        max_cost_usd: float | None = None,
    ) -> RunLimits:
        """Apply per agent limits. They can lower the platform limits, never raise them."""
        return RunLimits(
            max_steps=min(self.max_steps, max_steps or self.max_steps),
            max_tokens=min(self.max_tokens, max_tokens or self.max_tokens),
            max_cost_usd=min(self.max_cost_usd, max_cost_usd or self.max_cost_usd),
        )


class AgentDefinition(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    slug: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,62}$")
    name: str
    description: str
    #: Logical model name; resolved to a provider and model id by the registry.
    model: LogicalModel = "default"
    prompt: PromptTemplate
    #: Allowlist: the only tools this agent may call.
    tools: tuple[str, ...] = ()
    #: When set, the final answer must validate against this model.
    output_model: type[BaseModel] | None = None
    #: String field of ``output_model`` shown to the user as the answer text.
    output_text_field: str | None = None
    max_steps: int | None = None
    max_tokens: int | None = None
    max_cost_usd: float | None = None
    memory: Literal["window", "summary"] = "window"
    #: Which engine executes this agent. ``native`` is the built in loop; see
    #: ``agentic_runtime.engines`` for plugging in other frameworks.
    engine: str = "native"

    @model_validator(mode="after")
    def _check_output(self) -> Self:
        if self.output_model is None:
            if self.output_text_field is not None:
                raise ValueError("output_text_field requires output_model")
            return self
        field = self.output_model.model_fields.get(self.output_text_field or "")
        if field is None or field.annotation is not str:
            raise ValueError(
                f"agent {self.slug!r}: output_text_field must name a 'str' field of output_model"
            )
        return self


class AgentRegistry:
    def __init__(self, agents: Iterable[AgentDefinition] = ()) -> None:
        self._agents: dict[str, AgentDefinition] = {}
        for agent in agents:
            self.register(agent)

    def register(self, agent: AgentDefinition) -> AgentDefinition:
        if agent.slug in self._agents:
            raise ConfigurationError(f"agent {agent.slug!r} is registered twice")
        self._agents[agent.slug] = agent
        return agent

    def get(self, slug: str) -> AgentDefinition | None:
        return self._agents.get(slug)

    def require(self, slug: str) -> AgentDefinition:
        agent = self._agents.get(slug)
        if agent is None:
            raise ConfigurationError(f"agent {slug!r} is not defined in code")
        return agent

    def all(self) -> list[AgentDefinition]:
        return list(self._agents.values())
