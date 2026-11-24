"""Versioned prompt templates.

Resolution order for an agent's prompt: the tenant's active version in the
``prompt_versions`` table, otherwise the default shipped in code (reported as
version 0). The name and version used are stored on every run, together with
the fully rendered system prompt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from agentic_core.errors import NotFoundError
from agentic_db.models import PromptVersion
from agentic_db.uow import UnitOfWork
from agentic_runtime.agent import AgentDefinition, AgentRegistry
from agentic_runtime.prompts import render_prompt, validate_template
from agentic_services.audit import record_audit
from agentic_services.auth.principal import Principal

#: Variables every prompt template may use.
PROMPT_VARIABLES = ("tenant_name", "user_name", "current_date")


@dataclass(frozen=True, slots=True)
class ResolvedPrompt:
    name: str
    version: int
    text: str


def prompt_variables(principal: Principal) -> dict[str, Any]:
    return {
        "tenant_name": principal.tenant_name,
        "user_name": principal.display_name,
        "current_date": date.today().isoformat(),  # noqa: DTZ011 - a calendar date for the prompt
    }


class PromptService:
    def __init__(self, uow: UnitOfWork, agents: AgentRegistry) -> None:
        self._uow = uow
        self._agents = agents

    def _default(self, name: str) -> str:
        for agent in self._agents.all():
            if agent.prompt.name == name:
                return agent.prompt.template
        raise NotFoundError(f"prompt {name!r} is not defined")

    async def resolve(self, agent: AgentDefinition, principal: Principal) -> ResolvedPrompt:
        active = await self._uow.prompt_versions.active(agent.prompt.name)
        template, version = (
            (active.template, active.version) if active else (agent.prompt.template, 0)
        )
        return ResolvedPrompt(
            name=agent.prompt.name,
            version=version,
            text=render_prompt(template, prompt_variables(principal)),
        )

    async def versions(self, name: str) -> list[PromptVersion]:
        """Stored versions, newest first, preceded by nothing: version 0 is the code default."""
        self._default(name)
        return await self._uow.prompt_versions.versions(name)

    def default_template(self, name: str) -> str:
        return self._default(name)

    async def create_version(
        self, name: str, template: str, principal: Principal, *, activate: bool
    ) -> PromptVersion:
        self._default(name)
        # Reject templates that would fail at run time (typos, unknown variables).
        validate_template(template, prompt_variables(principal))
        if activate:
            await self._uow.prompt_versions.deactivate_all(name)
        version = await self._uow.prompt_versions.add(
            PromptVersion(
                name=name,
                version=await self._uow.prompt_versions.next_version(name),
                template=template,
                is_active=activate,
                created_by=principal.user_id,
            )
        )
        await record_audit(
            self._uow,
            principal,
            "prompt.version_created",
            target_type="prompt",
            target_id=name,
            detail={"version": version.version, "activated": activate},
        )
        return version

    async def activate(self, name: str, version: int, principal: Principal) -> PromptVersion | None:
        """Activate a stored version; ``version == 0`` reverts to the code default."""
        self._default(name)
        target = None
        if version != 0:
            target = await self._uow.prompt_versions.one_or_none(
                PromptVersion.name == name, PromptVersion.version == version
            )
            if target is None:
                raise NotFoundError(f"prompt {name!r} has no version {version}")
        await self._uow.prompt_versions.deactivate_all(name)
        if target is not None:
            await self._uow.session.refresh(target)
            target.is_active = True
        await record_audit(
            self._uow,
            principal,
            "prompt.version_activated",
            target_type="prompt",
            target_id=name,
            detail={"version": version},
        )
        return target
