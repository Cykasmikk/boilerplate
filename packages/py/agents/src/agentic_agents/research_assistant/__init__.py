"""The Research Assistant reference agent."""

from agentic_agents.research_assistant.agent import (
    AGENT,
    PROMPT,
    Citation,
    NoteSink,
    ResearchAnswer,
    save_note,
)

__all__ = ["AGENT", "PROMPT", "Citation", "NoteSink", "ResearchAnswer", "save_note"]
