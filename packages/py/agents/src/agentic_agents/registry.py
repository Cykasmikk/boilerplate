"""Every agent and tool the platform knows about.

Adding an agent is a code change in this package plus one line here; the
release job then syncs it into each tenant's ``agents`` table.
"""

from __future__ import annotations

from pathlib import Path

from agentic_agents import research_assistant
from agentic_runtime.agent import AgentDefinition, AgentRegistry
from agentic_runtime.tools.base import Tool, ToolRegistry
from agentic_runtime.tools.builtin import BUILTIN_TOOLS

AGENTS: tuple[AgentDefinition, ...] = (research_assistant.AGENT,)

#: Tools defined next to agents (built in and MCP tools are added separately).
AGENT_TOOLS: tuple[Tool, ...] = (research_assistant.save_note,)

#: Eval datasets, keyed by agent slug.
EVAL_DATASETS: dict[str, Path] = {
    research_assistant.AGENT.slug: Path(research_assistant.__file__).parent / "evals.jsonl",
}


def build_agent_registry() -> AgentRegistry:
    return AgentRegistry(AGENTS)


def build_tool_registry(extra: tuple[Tool, ...] | list[Tool] = ()) -> ToolRegistry:
    """Built in tools, agent tools and any extra (for example MCP) tools."""
    return ToolRegistry([*BUILTIN_TOOLS, *AGENT_TOOLS, *extra])
