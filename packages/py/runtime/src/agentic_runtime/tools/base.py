"""Tools: typed, permissioned, optionally approval gated functions for agents.

Define one with the :func:`tool` decorator. The JSON schema sent to the model
is derived from a Pydantic input model or, for simple tools, straight from the
function's type hints.

.. code-block:: python

    @tool(requires_approval=True, permission="notes:write")
    async def save_note(title: str, content: str, ctx: ToolContext) -> str:
        '''Save a note to the knowledge base.'''
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, get_type_hints, overload
from uuid import UUID

from pydantic import BaseModel, ValidationError, create_model

from agentic_core.errors import AppError, ConfigurationError
from agentic_core.logging import get_logger
from agentic_runtime.llm.schema import tool_input_schema
from agentic_runtime.llm.types import ToolSpec

log = get_logger(__name__)

Invoker = Callable[[dict[str, Any], "ToolContext"], Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class ToolContext:
    """What a tool may know about its caller, plus host provided services."""

    run_id: UUID | None = None
    tenant_id: UUID | None = None
    user_id: UUID | None = None
    permissions: frozenset[str] = frozenset()
    services: Mapping[str, object] = field(default_factory=dict)

    def service[T](self, key: str, kind: type[T]) -> T:
        """Fetch a host service (retriever, HTTP client, ...) with a type check."""
        value = self.services.get(key)
        if not isinstance(value, kind):
            raise ConfigurationError(f"tool service {key!r} is not available in this context")
        return value


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    content: str
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    invoker: Invoker
    #: Pause the run and wait for a human decision before executing.
    requires_approval: bool = False
    #: Permission the caller of the run must hold, checked on every call.
    required_permission: str | None = None
    timeout: float | None = None
    #: False for tools with side effects that must not be repeated after a crash.
    idempotent: bool = True
    source: str = "local"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name, description=self.description, input_schema=self.input_schema
        )

    async def invoke(self, arguments: dict[str, Any], ctx: ToolContext) -> str:
        return serialize_result(await self.invoker(arguments, ctx))


def serialize_result(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, BaseModel):
        return result.model_dump_json()
    if result is None:
        return "ok"
    return json.dumps(result, default=str)


@overload
def tool[F: Callable[..., Awaitable[Any]]](fn: F, /) -> Tool: ...
@overload
def tool(
    *,
    name: str | None = None,
    description: str | None = None,
    requires_approval: bool = False,
    permission: str | None = None,
    timeout: float | None = None,
    idempotent: bool = True,
) -> Callable[[Callable[..., Awaitable[Any]]], Tool]: ...
def tool(
    fn: Callable[..., Awaitable[Any]] | None = None,
    /,
    *,
    name: str | None = None,
    description: str | None = None,
    requires_approval: bool = False,
    permission: str | None = None,
    timeout: float | None = None,
    idempotent: bool = True,
) -> Tool | Callable[[Callable[..., Awaitable[Any]]], Tool]:
    """Turn an async function into a :class:`Tool`.

    Parameters are described either by one Pydantic model argument or by plain
    type hinted arguments. An argument annotated ``ToolContext`` receives the
    call context and is not exposed to the model.
    """

    def build(function: Callable[..., Awaitable[Any]]) -> Tool:
        if not inspect.iscoroutinefunction(function):
            raise TypeError(f"tool {function.__name__!r} must be an async function")
        hints = get_type_hints(function)
        parameters = list(inspect.signature(function).parameters.values())
        context_param = next((p.name for p in parameters if hints.get(p.name) is ToolContext), None)
        inputs = [p for p in parameters if p.name != context_param]

        single = hints.get(inputs[0].name) if len(inputs) == 1 else None
        if isinstance(single, type) and issubclass(single, BaseModel):
            input_model: type[BaseModel] = single
            model_param: str | None = inputs[0].name
        else:
            fields: dict[str, Any] = {}
            for parameter in inputs:
                if parameter.name not in hints:
                    raise TypeError(
                        f"tool {function.__name__!r}: parameter {parameter.name!r} needs a type hint"
                    )
                default = ... if parameter.default is inspect.Parameter.empty else parameter.default
                fields[parameter.name] = (hints[parameter.name], default)
            input_model = create_model(
                f"{function.__name__.title().replace('_', '')}Input", **fields
            )
            model_param = None

        async def invoker(arguments: dict[str, Any], ctx: ToolContext) -> Any:
            validated = input_model.model_validate(arguments)
            kwargs: dict[str, Any] = (
                {model_param: validated}
                if model_param is not None
                else {key: getattr(validated, key) for key in input_model.model_fields}
            )
            if context_param is not None:
                kwargs[context_param] = ctx
            return await function(**kwargs)

        doc = inspect.getdoc(function) or ""
        resolved = description or doc.split("\n\n")[0].replace("\n", " ").strip()
        if not resolved:
            raise TypeError(f"tool {function.__name__!r} needs a docstring or description")
        return Tool(
            name=name or function.__name__,
            description=resolved,
            input_schema=tool_input_schema(input_model),
            invoker=invoker,
            requires_approval=requires_approval,
            required_permission=permission,
            timeout=timeout,
            idempotent=idempotent,
        )

    return build(fn) if fn is not None else build


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        for item in tools:
            self.register(item)

    def register(self, item: Tool) -> Tool:
        if item.name in self._tools:
            raise ConfigurationError(f"tool {item.name!r} is registered twice")
        self._tools[item.name] = item
        return item

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def select(self, names: Iterable[str]) -> list[Tool]:
        """Resolve an agent's allowlist. Unknown names are a configuration error."""
        selected = []
        for name in names:
            found = self._tools.get(name)
            if found is None:
                raise ConfigurationError(f"tool {name!r} is not registered")
            selected.append(found)
        return selected

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)


async def run_tool(
    item: Tool, arguments: dict[str, Any], ctx: ToolContext, *, default_timeout: float
) -> ToolOutcome:
    """Execute a tool. Never raises: every failure becomes an error result the
    model can read, with internal details kept out of the message."""
    if item.required_permission and item.required_permission not in ctx.permissions:
        return ToolOutcome(
            f"Permission denied: this tool requires '{item.required_permission}'.", is_error=True
        )
    limit = item.timeout or default_timeout
    try:
        async with asyncio.timeout(limit):
            return ToolOutcome(await item.invoke(arguments, ctx))
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
            for error in exc.errors(include_url=False)[:8]
        )
        return ToolOutcome(f"Invalid arguments: {problems}", is_error=True)
    except TimeoutError:
        return ToolOutcome(f"Tool timed out after {limit:g} seconds.", is_error=True)
    except AppError as exc:
        return ToolOutcome(f"Tool error: {exc.detail}", is_error=True)
    except Exception:
        log.exception("tool_crashed", tool=item.name)
        return ToolOutcome("Tool failed with an internal error.", is_error=True)
