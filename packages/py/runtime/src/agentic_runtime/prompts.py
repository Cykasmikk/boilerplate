"""Prompt templates.

Templates are Jinja2, rendered in a sandbox with strict undefined variables so
a typo fails loudly instead of sending a half empty prompt. Defaults live in
code next to their agent; tenants can override them with versioned rows in the
``prompt_versions`` table, and the version used is recorded on every run.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment
from pydantic import BaseModel

from agentic_core.errors import UnprocessableError

# Prompts are plain text sent to a model, not HTML, so escaping would corrupt them.
_environment = SandboxedEnvironment(
    autoescape=False,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=False,
)


class PromptTemplate(BaseModel):
    name: str
    template: str


def render_prompt(template: str, variables: Mapping[str, Any]) -> str:
    try:
        return _environment.from_string(template).render(**variables).strip()
    except TemplateError as exc:
        raise UnprocessableError(f"prompt template could not be rendered: {exc}") from exc


def validate_template(template: str, variables: Mapping[str, Any]) -> None:
    """Raise :class:`UnprocessableError` if ``template`` does not render."""
    render_prompt(template, variables)
