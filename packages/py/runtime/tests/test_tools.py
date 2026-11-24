"""The @tool decorator, the registry, tool execution and the built in tools."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx
from pydantic import BaseModel, Field

from agentic_core.errors import ConfigurationError
from agentic_core.net import EgressPolicy
from agentic_runtime.errors import ToolError
from agentic_runtime.retrieval import InMemoryRetriever, reciprocal_rank_fusion
from agentic_runtime.tools.base import (
    Tool,
    ToolContext,
    ToolRegistry,
    run_tool,
    serialize_result,
    tool,
)
from agentic_runtime.tools.builtin import html_to_text, http_fetch, retrieve

CTX = ToolContext()


class SearchInput(BaseModel):
    query: str = Field(description="What to search for.")
    limit: int = Field(default=3, ge=1, le=10)


@tool(requires_approval=True, permission="search:use", timeout=5, idempotent=False)
async def search(args: SearchInput, ctx: ToolContext) -> dict[str, object]:
    """Search something.

    Longer explanation that is not part of the description.
    """
    return {"query": args.query, "limit": args.limit, "tenant": str(ctx.tenant_id)}


@tool
async def add(a: int, b: int = 2) -> int:
    """Add two integers."""
    return a + b


def test_schema_is_derived_from_a_pydantic_model() -> None:
    assert search.name == "search"
    assert search.description == "Search something."
    assert search.requires_approval
    assert search.required_permission == "search:use"
    assert not search.idempotent
    schema = search.input_schema
    assert schema["required"] == ["query"]
    assert schema["properties"]["limit"] == {
        "default": 3,
        "maximum": 10,
        "minimum": 1,
        "type": "integer",
    }
    assert schema["properties"]["query"]["description"] == "What to search for."
    assert "title" not in json.dumps(schema)
    assert search.spec.input_schema == schema


def test_schema_is_derived_from_type_hints() -> None:
    assert add.input_schema == {
        "type": "object",
        "properties": {"a": {"type": "integer"}, "b": {"default": 2, "type": "integer"}},
        "required": ["a"],
    }


async def test_invoke_validates_and_injects_context() -> None:
    assert await add.invoke({"a": 1}, CTX) == "3"
    assert await add.invoke({"a": "4", "b": 5}, CTX) == "9"
    result = json.loads(await search.invoke({"query": "x"}, CTX))
    assert result == {"query": "x", "limit": 3, "tenant": "None"}


def test_decorator_rejects_bad_functions() -> None:
    with pytest.raises(TypeError, match="async"):
        tool(lambda x: x)  # type: ignore[arg-type,return-value]

    with pytest.raises(TypeError, match="type hint"):

        @tool
        async def untyped(x) -> str:  # type: ignore[no-untyped-def]
            """Doc."""
            return str(x)

    with pytest.raises(TypeError, match="docstring"):

        @tool
        async def undocumented(x: int) -> int:
            return x


def test_serialize_result() -> None:
    assert serialize_result("text") == "text"
    assert serialize_result(None) == "ok"
    assert serialize_result({"a": 1}) == '{"a": 1}'
    assert serialize_result(SearchInput(query="q")) == '{"query":"q","limit":3}'


def test_registry_allowlist_and_duplicates() -> None:
    registry = ToolRegistry([add, search])
    assert len(registry) == 2
    assert "add" in registry
    assert registry.get("missing") is None
    assert [t.name for t in registry.select(["search"])] == ["search"]
    assert [t.name for t in registry.all()] == ["add", "search"]
    with pytest.raises(ConfigurationError, match="not registered"):
        registry.select(["nope"])
    with pytest.raises(ConfigurationError, match="twice"):
        registry.register(add)


async def test_run_tool_turns_every_failure_into_an_error_result() -> None:
    @tool
    async def slow() -> str:
        """Sleep."""
        await asyncio.sleep(1)
        return "late"

    @tool
    async def expected() -> str:
        """Raise a tool error."""
        raise ToolError("record 42 does not exist")

    @tool
    async def bug() -> str:
        """Raise something unexpected."""
        raise RuntimeError("secret internal detail")

    ok = await run_tool(add, {"a": 1}, CTX, default_timeout=1)
    assert (ok.content, ok.is_error) == ("3", False)

    invalid = await run_tool(add, {"a": "x"}, CTX, default_timeout=1)
    assert invalid.is_error
    assert invalid.content.startswith("Invalid arguments: a:")

    timed_out = await run_tool(slow, {}, CTX, default_timeout=0.01)
    assert timed_out.content == "Tool timed out after 0.01 seconds."

    known = await run_tool(expected, {}, CTX, default_timeout=1)
    assert known.content == "Tool error: record 42 does not exist"

    crashed = await run_tool(bug, {}, CTX, default_timeout=1)
    assert crashed.is_error
    assert "secret" not in crashed.content

    denied = await run_tool(search, {"query": "q"}, CTX, default_timeout=1)
    assert "Permission denied" in denied.content


def test_context_service_lookup_is_type_checked() -> None:
    ctx = ToolContext(services={"number": 3})
    assert ctx.service("number", int) == 3
    with pytest.raises(ConfigurationError):
        ctx.service("number", str)
    with pytest.raises(ConfigurationError):
        ctx.service("missing", int)


# --------------------------------------------------------------------------- retrieve
CORPUS = [
    ("Leave policy", "Employees receive 25 days of annual leave per calendar year."),
    ("Expenses", "Submit expense reports within 30 days with itemised receipts."),
    ("Security", "Rotate API keys every 90 days and never commit secrets."),
]


def test_reciprocal_rank_fusion() -> None:
    scores = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a"], ["b"]], k=60)
    assert sorted(scores, key=lambda key: -scores[key]) == ["b", "a", "c"]
    assert scores["c"] == pytest.approx(1 / 63)


async def test_in_memory_retriever_ranks_the_relevant_document_first() -> None:
    retriever = InMemoryRetriever(CORPUS)
    hits = await retriever.search("How many days of annual leave do employees get?", limit=2)
    assert hits[0].title == "Leave policy"
    assert hits[0].vector_rank == 1
    assert hits[0].text_rank == 1
    assert len(hits) <= 2
    assert await retriever.search("zzzz qqqq") == []


async def test_retrieve_tool_returns_citable_passages() -> None:
    ctx = ToolContext(
        permissions=frozenset({"documents:read"}), services={"retriever": InMemoryRetriever(CORPUS)}
    )
    outcome = await run_tool(retrieve, {"query": "expense receipts"}, ctx, default_timeout=2)
    assert not outcome.is_error
    results = json.loads(outcome.content)["results"]
    assert results[0]["title"] == "Expenses"
    assert set(results[0]) == {"document_id", "title", "content", "score"}
    assert retrieve.required_permission == "documents:read"


# --------------------------------------------------------------------------- http_fetch
async def _resolve_public(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


def _http_ctx(client: httpx.AsyncClient, *allow: str) -> ToolContext:
    return ToolContext(
        services={"egress": EgressPolicy(allow, resolver=_resolve_public), "http": client}
    )


@respx.mock
async def test_http_fetch_returns_text_for_allowed_hosts() -> None:
    respx.get("https://docs.example.com/page").respond(
        200,
        html="<html><script>evil()</script><body><h1>Title</h1><p>Hello&nbsp;world</p></body></html>",
    )
    async with httpx.AsyncClient() as client:
        outcome = await run_tool(
            http_fetch,
            {"url": "https://docs.example.com/page"},
            _http_ctx(client, "*.example.com"),
            default_timeout=5,
        )
    body = json.loads(outcome.content)
    assert body["status"] == 200
    assert "Title" in body["content"]
    assert "evil" not in body["content"]
    assert body["truncated"] is False


@respx.mock
async def test_http_fetch_refuses_hosts_off_the_allowlist() -> None:
    route = respx.get("https://evil.test/").respond(200, text="gotcha")
    async with httpx.AsyncClient() as client:
        outcome = await run_tool(
            http_fetch,
            {"url": "https://evil.test/"},
            _http_ctx(client, "example.com"),
            default_timeout=5,
        )
    assert outcome.is_error
    assert "egress allowlist" in outcome.content
    assert not route.called


@respx.mock
async def test_http_fetch_checks_every_redirect_hop() -> None:
    respx.get("https://example.com/start").respond(
        302, headers={"location": "https://internal.test/admin"}
    )
    target = respx.get("https://internal.test/admin").respond(200, text="secret")
    async with httpx.AsyncClient() as client:
        outcome = await run_tool(
            http_fetch,
            {"url": "https://example.com/start"},
            _http_ctx(client, "example.com"),
            default_timeout=5,
        )
    assert outcome.is_error
    assert not target.called


@respx.mock
async def test_http_fetch_follows_allowed_redirects_and_truncates() -> None:
    respx.get("https://example.com/a").respond(301, headers={"location": "/b"})
    respx.get("https://example.com/b").respond(200, text="x" * 500)
    async with httpx.AsyncClient() as client:
        outcome = await run_tool(
            http_fetch,
            {"url": "https://example.com/a", "max_chars": 200},
            _http_ctx(client, "example.com"),
            default_timeout=5,
        )
    body = json.loads(outcome.content)
    assert body["url"] == "https://example.com/b"
    assert len(body["content"]) == 200
    assert body["truncated"] is True


@respx.mock
async def test_http_fetch_gives_up_on_redirect_loops() -> None:
    respx.get("https://example.com/loop").respond(302, headers={"location": "/loop"})
    async with httpx.AsyncClient() as client:
        outcome = await run_tool(
            http_fetch,
            {"url": "https://example.com/loop"},
            _http_ctx(client, "example.com"),
            default_timeout=5,
        )
    assert outcome.content == "Tool error: too many redirects"


def test_html_to_text() -> None:
    assert html_to_text("<p>a &amp; b</p>\n\n\n<style>x{}</style><div>c</div>") == "a & b\n\nc"


def test_tool_dataclass_is_usable_directly() -> None:
    async def invoke(arguments: dict[str, object], _ctx: ToolContext) -> str:
        return "raw"

    direct = Tool(name="raw", description="d", input_schema={"type": "object"}, invoker=invoke)
    assert direct.source == "local"
