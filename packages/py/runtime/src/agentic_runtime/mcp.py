"""Model Context Protocol client: load tools from configured MCP servers.

Each server in ``MCP_SERVERS`` is connected once per process (stdio subprocess
or streamable HTTP) and its tools are registered as ``mcp__<server>__<tool>``
in the same :class:`ToolRegistry` as local tools, so allowlists, approvals,
timeouts, tracing and guardrails apply to them identically.

MCP tools require approval by default (``requires_approval`` in the server
config): their behaviour is defined outside this codebase.

Tool definitions are untrusted too (OWASP LLM01:2026 mitigation 10, ASI04):

* ``tools`` limits a server to the tools you reviewed.
* ``tools_sha256`` pins the reviewed definitions. A server whose tools change
  later is refused. The current fingerprint is logged on every connect.
* A tool whose description contains instruction like text is never registered.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from typing import Any

from mcp import Client, StdioServerParameters

from agentic_core.logging import get_logger
from agentic_core.settings import McpServerConfig
from agentic_runtime.errors import ToolError
from agentic_runtime.guardrails import looks_like_injection
from agentic_runtime.tools.base import Tool, ToolContext

log = get_logger(__name__)

Connector = Callable[[McpServerConfig], Any]


def _default_target(config: McpServerConfig) -> Any:
    if config.transport == "stdio":
        assert config.command is not None
        return StdioServerParameters(
            command=config.command, args=config.args, env=config.env or None
        )
    assert config.url is not None
    if config.headers:
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        return streamable_http_client(
            config.url, http_client=create_mcp_http_client(headers=config.headers)
        )
    return config.url


class McpToolLoader:
    """Owns the MCP connections for the lifetime of the process."""

    def __init__(
        self,
        servers: Sequence[McpServerConfig],
        *,
        target: Connector = _default_target,
        connect_timeout: float = 30.0,
    ) -> None:
        self._servers = list(servers)
        self._target = target
        self._connect_timeout = connect_timeout
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self) -> list[Tool]:
        """Connect to every server and return its tools.

        A server that cannot be reached is logged and skipped so one broken
        integration does not stop the platform from starting.
        """
        tools: list[Tool] = []
        for config in self._servers:
            ready: asyncio.Future[list[Tool]] = asyncio.get_running_loop().create_future()
            # Each connection lives in its own task: MCP transports use cancel
            # scopes that must be entered and exited by the same task.
            task = asyncio.create_task(self._serve(config, ready), name=f"mcp:{config.name}")
            self._tasks.append(task)
            try:
                loaded = await asyncio.wait_for(asyncio.shield(ready), self._connect_timeout)
            except Exception as exc:
                log.error("mcp_server_unavailable", server=config.name, error=str(exc)[:300])
                task.cancel()
                continue
            log.info("mcp_server_connected", server=config.name, tools=[t.name for t in loaded])
            tools += loaded
        return tools

    async def _serve(self, config: McpServerConfig, ready: asyncio.Future[list[Tool]]) -> None:
        try:
            async with Client(self._target(config)) as client:
                listed = await client.list_tools()
                ready.set_result(_select_tools(config, client, list(listed.tools)))
                await self._stop.wait()
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                log.error("mcp_connection_lost", server=config.name, error=str(exc)[:300])

    async def aclose(self) -> None:
        self._stop.set()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=10)
        for task in self._tasks:
            if not task.done():
                task.cancel()
        self._tasks.clear()


def _schema_of(spec: Any) -> dict[str, Any]:
    return dict(getattr(spec, "input_schema", None) or getattr(spec, "inputSchema", None) or {})


def tools_fingerprint(specs: Sequence[Any]) -> str:
    """SHA-256 over the tool names, descriptions and input schemas, order independent."""
    canonical = sorted(
        (spec.name, spec.description or "", json.dumps(_schema_of(spec), sort_keys=True))
        for spec in specs
    )
    return hashlib.sha256(json.dumps(canonical).encode()).hexdigest()


def _select_tools(config: McpServerConfig, client: Client, specs: list[Any]) -> list[Tool]:
    if config.tools is not None:
        allowed = set(config.tools)
        missing = sorted(allowed - {spec.name for spec in specs})
        if missing:
            log.warning("mcp_allowlisted_tools_missing", server=config.name, tools=missing)
        specs = [spec for spec in specs if spec.name in allowed]
    fingerprint = tools_fingerprint(specs)
    log.info("mcp_tools_fingerprint", server=config.name, tools_sha256=fingerprint)
    if config.tools_sha256 is not None and fingerprint != config.tools_sha256:
        raise ToolError(
            f"MCP server {config.name!r} changed its tool definitions since they were "
            "pinned (tools_sha256); review them and update the pin"
        )
    selected: list[Tool] = []
    for spec in specs:
        if looks_like_injection(f"{spec.name}\n{spec.description or ''}"):
            log.error("mcp_tool_refused", server=config.name, tool=spec.name, reason="injection")
            continue
        selected.append(_to_tool(config, client, spec))
    return selected


def _to_tool(config: McpServerConfig, client: Client, spec: Any) -> Tool:
    remote_name: str = spec.name

    async def invoke(arguments: dict[str, Any], _ctx: ToolContext) -> str:
        result = await client.call_tool(remote_name, arguments)
        text = "\n".join(
            str(getattr(block, "text", ""))
            for block in result.content
            if getattr(block, "type", "") == "text"
        )
        if getattr(result, "is_error", False) or getattr(result, "isError", False):
            raise ToolError(text or "the MCP tool reported an error")
        return text or "ok"

    schema = _schema_of(spec)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return Tool(
        name=f"mcp__{config.name}__{remote_name}",
        description=spec.description or f"{remote_name} (MCP server {config.name})",
        input_schema=schema,
        invoker=invoke,
        requires_approval=config.requires_approval,
        idempotent=False,
        source=f"mcp:{config.name}",
    )
