"""Deterministic provider for tests, evals, CI and key free local development.

Two modes:

* **Scripted**: pass ``script=[...]`` with responses (or exceptions) that are
  returned in order. Used by unit tests to drive exact loop behaviour.
* **Heuristic** (default): a small rule based "model" that calls each
  available tool once when it can fill the required arguments, then writes a
  final answer from the tool results, honouring ``response_schema``. This is
  what makes the reference agent usable end to end with no API key.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from agentic_runtime.errors import ProviderError
from agentic_runtime.llm.base import BaseProvider, estimate_message_tokens, estimate_tokens
from agentic_runtime.llm.types import (
    ChatRequest,
    ChatResponse,
    EmbeddingResponse,
    ResponseDone,
    StreamEvent,
    TextDelta,
    ToolCallRequest,
    ToolSpec,
    Usage,
)
from agentic_schemas.enums import MessageRole

ScriptItem = ChatResponse | Exception | Callable[[ChatRequest], ChatResponse]

_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_WORD = re.compile(r"[a-z0-9]+")
_TEXT_FIELDS = ("answer", "summary", "text", "response", "content", "result", "message")
_ALIASES = {
    "quote": ("quote", "content", "snippet", "text"),
    "title": ("title", "document_title", "name", "filename"),
    "url": ("url", "source", "link"),
}


class FakeProvider(BaseProvider):
    name = "fake"

    def __init__(
        self,
        script: Sequence[ScriptItem] | None = None,
        *,
        stream_delay: float = 0.0,
        fail_times: int = 0,
        error: Exception | None = None,
    ) -> None:
        self._script = list(script) if script is not None else None
        self._stream_delay = stream_delay
        self._fail_times = fail_times
        self._error = error
        self.requests: list[ChatRequest] = []

    def enqueue(self, *items: ScriptItem) -> None:
        """Append scripted responses (switches the provider to scripted mode)."""
        self._script = [*(self._script or []), *items]

    # ------------------------------------------------------------------ chat
    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request.model_copy(deep=True))
        if self._fail_times > 0:
            self._fail_times -= 1
            raise self._error or ProviderError(
                "simulated provider outage", provider=self.name, retryable=True
            )
        if self._script is not None:
            if not self._script:
                raise ProviderError("fake script exhausted", provider=self.name)
            item = self._script.pop(0)
            if isinstance(item, Exception):
                raise item
            response = item(request) if callable(item) else item
        else:
            response = self._heuristic(request)
        usage = response.usage
        if usage.input_tokens == 0 and usage.output_tokens == 0:
            arguments = "".join(json.dumps(call.arguments) for call in response.tool_calls)
            usage = Usage(
                input_tokens=estimate_message_tokens(request.messages),
                output_tokens=estimate_tokens(response.content + arguments),
            )
        return response.model_copy(
            update={"provider": self.name, "model": request.model or "fake-chat", "usage": usage}
        )

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        response = await self.complete(request)
        for piece in re.findall(r"\S+\s*", response.content):
            if self._stream_delay:
                await asyncio.sleep(self._stream_delay)
            yield TextDelta(text=piece)
        yield ResponseDone(response=response)

    # ------------------------------------------------------------ embeddings
    async def embed(
        self, model: str, texts: Sequence[str], *, dimensions: int | None = None
    ) -> EmbeddingResponse:
        size = dimensions or 1024
        return EmbeddingResponse(
            vectors=[hash_embedding(text, size) for text in texts],
            usage=Usage(input_tokens=sum(estimate_tokens(text) for text in texts)),
            provider=self.name,
            model=model or "fake-embedding",
        )

    # ------------------------------------------------------------- heuristic
    def _heuristic(self, request: ChatRequest) -> ChatResponse:
        last_user = max(
            (i for i, m in enumerate(request.messages) if m.role == MessageRole.USER), default=-1
        )
        question = request.messages[last_user].content if last_user >= 0 else ""
        turn = request.messages[last_user + 1 :]
        called = {call.name for message in turn for call in message.tool_calls}
        names = {call.id: call.name for message in request.messages for call in message.tool_calls}
        results = [
            (names.get(message.tool_call_id or "", "tool"), message.content)
            for message in turn
            if message.role == MessageRole.TOOL
        ]
        for tool in request.tools:
            if tool.name in called:
                continue
            arguments = _arguments_for(tool, question, results)
            if arguments is None:
                continue
            return ChatResponse(
                tool_calls=[
                    ToolCallRequest(
                        id=f"fake_{len(names) + 1}", name=tool.name, arguments=arguments
                    )
                ],
                finish_reason="tool_calls",
            )
        answer = _compose_answer(question, results)
        if request.response_schema is not None:
            payload = _fill_schema(
                request.response_schema, request.response_schema, answer, results
            )
            return ChatResponse(content=json.dumps(payload))
        return ChatResponse(content=answer)


_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "get",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "may",
        "must",
        "of",
        "on",
        "or",
        "our",
        "should",
        "that",
        "the",
        "their",
        "they",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
    ]
)


def content_words(text: str) -> list[str]:
    """Lowercased words without stopwords, crudely stemmed (rotated -> rotat, keys -> key)."""
    words = []
    for word in _WORD.findall(text.lower()):
        if word in _STOPWORDS:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if len(word) > len(suffix) + 3 and word.endswith(suffix):
                word = word[: -len(suffix)]
                break
        words.append(word)
    return words


def hash_embedding(text: str, dimensions: int) -> list[float]:
    """Feature hashing bag of words, L2 normalised.

    Texts that share words get a high cosine similarity, so vector search
    behaves sensibly in tests and demos without a real embedding model.
    """
    vector = [0.0] * dimensions
    for word in content_words(text):
        digest = hashlib.blake2b(word.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    return [value / norm for value in vector]


def _arguments_for(
    tool: ToolSpec, question: str, results: list[tuple[str, str]]
) -> dict[str, Any] | None:
    properties: dict[str, dict[str, Any]] = tool.input_schema.get("properties", {})
    arguments: dict[str, Any] = {}
    for name in tool.input_schema.get("required", []):
        spec = properties.get(name, {})
        value = _value_for(name, spec, question, results)
        if value is None:
            return None
        arguments[name] = value
    return arguments


def _value_for(
    name: str, spec: dict[str, Any], question: str, results: list[tuple[str, str]]
) -> Any:
    if "const" in spec:
        return spec["const"]
    if spec.get("enum"):
        return spec["enum"][0]
    kind = spec.get("type")
    if kind == "string":
        if spec.get("format") == "uri" or name in ("url", "uri", "link"):
            match = _URL.search(question)
            return match.group(0) if match else None
        if name in ("content", "body", "note", "notes", "summary"):
            text = _compose_answer(question, results)
        elif name in ("title", "name", "subject"):
            text = question.strip().splitlines()[0][:80] if question.strip() else "Untitled"
        else:
            text = question
        limit = spec.get("maxLength")
        return text[:limit] if isinstance(limit, int) else text
    if kind == "integer":
        return int(spec.get("default", spec.get("minimum", 1)))
    if kind == "number":
        return float(spec.get("default", spec.get("minimum", 1)))
    if kind == "boolean":
        return bool(spec.get("default", False))
    if kind == "array":
        return []
    if kind == "object":
        return {}
    return question


def _records(results: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Every list of objects found in JSON tool results, flattened."""
    found: list[dict[str, Any]] = []
    for _name, content in results:
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            continue
        candidates = [parsed] if isinstance(parsed, list) else []
        if isinstance(parsed, dict):
            candidates += [value for value in parsed.values() if isinstance(value, list)]
        for candidate in candidates:
            found += [item for item in candidate if isinstance(item, dict)]
    return found


def _compose_answer(question: str, results: list[tuple[str, str]]) -> str:
    records = [record for record in _records(results) if record.get("content")]
    if records:
        lines = [
            f"{str(record['content']).strip()[:320]} [{index}]"
            for index, record in enumerate(records[:3], start=1)
        ]
        sources = ", ".join(
            f"[{index}] {record.get('title', 'source')}"
            for index, record in enumerate(records[:3], start=1)
        )
        return f"Here is what the knowledge base says about your question.\n\n{' '.join(lines)}\n\nSources: {sources}"
    if results:
        summary = "; ".join(f"{name}: {content.strip()[:160]}" for name, content in results)
        return f"I used {len(results)} tool result(s) to answer. {summary}"
    return (
        f"(fake model) You said: {question.strip()}" if question.strip() else "(fake model) Hello."
    )


def _resolve(node: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    reference = node.get("$ref")
    if isinstance(reference, str) and reference.startswith("#/"):
        target: Any = root
        for part in reference[2:].split("/"):
            target = target[part]
        return _resolve(target, root)
    for key in ("anyOf", "oneOf"):
        options = [option for option in node.get(key, []) if option.get("type") != "null"]
        if options:
            return _resolve(options[0], root)
    return node


def _fill_schema(
    node: dict[str, Any],
    root: dict[str, Any],
    answer: str,
    results: list[tuple[str, str]],
    name: str = "",
) -> Any:
    node = _resolve(node, root)
    kind = node.get("type")
    if kind == "object" or "properties" in node:
        return {
            key: _fill_schema(spec, root, answer, results, key)
            for key, spec in node.get("properties", {}).items()
        }
    if kind == "array":
        item = _resolve(node.get("items", {}), root)
        fields: dict[str, dict[str, Any]] = item.get("properties", {})
        if not fields:
            return []
        rows = []
        for record in _records(results):
            if not any(alias in record for key in fields for alias in _ALIASES.get(key, (key,))):
                continue
            rows.append({key: _project(key, spec, record, root) for key, spec in fields.items()})
        return rows[:5]
    if node.get("enum"):
        return node["enum"][0]
    if kind == "string":
        return answer if name in _TEXT_FIELDS else ""
    if kind == "number":
        return 0.5 if results else 0.2
    if kind == "integer":
        return len(results)
    if kind == "boolean":
        return bool(results)
    return None


def _project(key: str, spec: dict[str, Any], record: dict[str, Any], root: dict[str, Any]) -> Any:
    kind = _resolve(spec, root).get("type")
    for alias in _ALIASES.get(key, (key,)):
        if alias in record:
            value = record[alias]
            if kind == "string":
                return str(value)[:280]
            return value
    return {"string": "", "number": 0.0, "integer": 0, "boolean": False, "array": []}.get(str(kind))
