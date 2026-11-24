"""Tools that ship with the runtime: knowledge base retrieval and HTTP fetch."""

from __future__ import annotations

import html
import re
from urllib.parse import urljoin

import httpx
from pydantic import AnyHttpUrl, BaseModel, Field

from agentic_core.net import EgressPolicy
from agentic_runtime.errors import ToolError
from agentic_runtime.retrieval import Retriever
from agentic_runtime.tools.base import ToolContext, tool

_MAX_RESPONSE_BYTES = 1_000_000
_MAX_REDIRECTS = 3
_SCRIPT = re.compile(r"<(script|style|noscript)\b.*?</\1>", re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_BLANK = re.compile(r"\n\s*\n+")


class RetrieveInput(BaseModel):
    query: str = Field(min_length=1, max_length=1000, description="What to look for.")
    limit: int = Field(default=5, ge=1, le=10, description="Maximum number of passages.")


@tool(name="retrieve", permission="documents:read")
async def retrieve(args: RetrieveInput, ctx: ToolContext) -> dict[str, object]:
    """Search the organisation's knowledge base and return the most relevant passages.

    Use this before answering questions about internal documents. Results are
    passages with a document id and title that you must cite.
    """
    chunks = await ctx.service("retriever", Retriever).search(args.query, limit=args.limit)  # type: ignore[type-abstract]
    return {
        "results": [
            {
                "document_id": str(chunk.document_id),
                "title": chunk.title,
                "content": chunk.content,
                "score": round(chunk.score, 6),
            }
            for chunk in chunks
        ]
    }


class HttpFetchInput(BaseModel):
    url: AnyHttpUrl = Field(description="Absolute http(s) URL to fetch.")
    max_chars: int = Field(
        default=8000, ge=200, le=40_000, description="Truncate the body to this."
    )


@tool(name="http_fetch", timeout=20.0)
async def http_fetch(args: HttpFetchInput, ctx: ToolContext) -> dict[str, object]:
    """Fetch a web page or JSON document over HTTP GET and return its text.

    Only hosts on the deployment's egress allowlist can be reached.
    """
    policy = ctx.service("egress", EgressPolicy)
    client = ctx.service("http", httpx.AsyncClient)
    url = str(args.url)
    for _ in range(_MAX_REDIRECTS + 1):
        # Every hop is checked, so a redirect cannot escape the allowlist.
        await policy.check(url)
        async with client.stream("GET", url, follow_redirects=False) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise ToolError("redirect without a Location header")
                url = urljoin(url, location)
                continue
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > _MAX_RESPONSE_BYTES:
                    break
            content_type = response.headers.get("content-type", "")
            text = bytes(body[:_MAX_RESPONSE_BYTES]).decode(response.encoding or "utf-8", "replace")
            if "html" in content_type:
                text = html_to_text(text)
            return {
                "url": url,
                "status": response.status_code,
                "content_type": content_type,
                "content": text[: args.max_chars],
                "truncated": len(text) > args.max_chars,
            }
    raise ToolError("too many redirects")


def html_to_text(markup: str) -> str:
    """Cheap, dependency free HTML to text for tool output (not for parsing)."""
    text = _TAG.sub(" ", _SCRIPT.sub(" ", markup))
    text = html.unescape(text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return _BLANK.sub("\n\n", "\n".join(lines)).strip()


BUILTIN_TOOLS = (retrieve, http_fetch)
