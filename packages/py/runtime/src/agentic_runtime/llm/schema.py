"""JSON schema helpers for tool inputs and structured output."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

from agentic_runtime.errors import InvalidOutputError

# Keywords that strict structured output modes reject. Constraints are still
# enforced, by validating the model's answer against the Pydantic model.
_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
        "minLength", "maxLength", "pattern", "minItems", "maxItems", "uniqueItems",
        "default", "examples", "title",
    }
)  # fmt: skip
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def tool_input_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema for a tool's arguments, without Pydantic's cosmetic titles."""
    schema = model.model_json_schema()
    _strip(schema, {"title"})
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Rewrite a schema for strict structured output.

    Every object gets ``additionalProperties: false`` and lists all properties
    as required; unsupported validation keywords are removed.
    """
    result = copy.deepcopy(schema)
    _strip(result, _UNSUPPORTED_KEYWORDS)
    _close_objects(result)
    return result


def _strip(node: Any, keywords: frozenset[str] | set[str]) -> None:
    if isinstance(node, dict):
        properties = node.get("properties")
        for key in [k for k in node if k in keywords]:
            del node[key]
        for key, value in node.items():
            # Property *names* may collide with keywords; only strip inside them.
            if key == "properties" and isinstance(properties, dict):
                for prop in value.values():
                    _strip(prop, keywords)
            else:
                _strip(value, keywords)
    elif isinstance(node, list):
        for item in node:
            _strip(item, keywords)


def _close_objects(node: Any) -> None:
    if isinstance(node, dict):
        if node.get("type") == "object" or "properties" in node:
            properties = node.setdefault("properties", {})
            node["additionalProperties"] = False
            node["required"] = list(properties)
        for value in node.values():
            _close_objects(value)
    elif isinstance(node, list):
        for item in node:
            _close_objects(item)


def extract_json(text: str) -> Any:
    """Parse JSON from model output, tolerating code fences and surrounding prose."""
    candidates = [text.strip()]
    candidates += [match.strip() for match in _FENCE.findall(text)]
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    raise InvalidOutputError("the response did not contain valid JSON")


def parse_structured[T: BaseModel](text: str, model: type[T]) -> T:
    """Validate model output against ``model``. Raises :class:`InvalidOutputError`."""
    try:
        return model.model_validate(extract_json(text))
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
            for error in exc.errors(include_url=False)[:8]
        )
        raise InvalidOutputError(f"output did not match the schema: {problems}") from exc
