"""OpenAI Chat Completions wire protocol over plain HTTP.

The protocol is implemented by OpenAI, Azure OpenAI and most self hosted
servers (vLLM, Ollama, LiteLLM, TGI, gateways), which is what makes air gapped
deployments possible: point ``OPENAI_BASE_URL`` at an internal endpoint.
Using ``httpx`` directly keeps the adapter independent of any one vendor SDK
(ADR 0006) and gets OpenTelemetry HTTP spans for free.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from agentic_runtime.errors import ProviderError
from agentic_runtime.llm.base import BaseProvider
from agentic_runtime.llm.schema import strict_schema
from agentic_runtime.llm.types import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    EmbeddingResponse,
    FinishReason,
    ResponseDone,
    StreamEvent,
    TextDelta,
    ToolCallRequest,
    Usage,
)
from agentic_schemas.enums import MessageRole

_FINISH: dict[str, FinishReason] = {
    "stop": "stop",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "length": "length",
    "content_filter": "refusal",
}
_RETRYABLE_STATUS = frozenset({408, 409, 429})


class OpenAIProvider(BaseProvider):
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout: float = 120.0,
        compat_mode: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._compat_mode = compat_mode
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0))

    # ----------------------------------------------------- endpoint details
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

    def _chat_url(self, model: str) -> str:
        return f"{self._base_url}/chat/completions"

    def _embeddings_url(self, model: str) -> str:
        return f"{self._base_url}/embeddings"

    # -------------------------------------------------------------- request
    def _body(self, request: ChatRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [to_openai_message(message) for message in request.messages],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        body["max_tokens" if self._compat_mode else "max_completion_tokens"] = (
            request.max_output_tokens
        )
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.input_schema,
                    },
                }
                for tool in request.tools
            ]
        if request.response_schema is not None:
            schema = (
                request.response_schema
                if self._compat_mode
                else strict_schema(request.response_schema)
            )
            json_schema: dict[str, Any] = {"name": request.response_schema_name, "schema": schema}
            if not self._compat_mode:
                json_schema["strict"] = True
            body["response_format"] = {"type": "json_schema", "json_schema": json_schema}
        return body

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        content: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage = Usage()
        finish: FinishReason = "other"
        model = request.model
        try:
            async with self._client.stream(
                "POST",
                self._chat_url(request.model),
                headers=self._headers(),
                json=self._body(request),
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise self._status_error(response)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    chunk = json.loads(payload)
                    model = chunk.get("model") or model
                    if chunk.get("usage"):
                        usage = Usage(
                            input_tokens=int(chunk["usage"].get("prompt_tokens", 0)),
                            output_tokens=int(chunk["usage"].get("completion_tokens", 0)),
                        )
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            content.append(delta["content"])
                            yield TextDelta(text=delta["content"])
                        for call in delta.get("tool_calls") or []:
                            slot = calls.setdefault(
                                int(call.get("index", 0)), {"id": "", "name": "", "arguments": ""}
                            )
                            function = call.get("function") or {}
                            slot["id"] = call.get("id") or slot["id"]
                            slot["name"] = function.get("name") or slot["name"]
                            slot["arguments"] += function.get("arguments") or ""
                        if choice.get("finish_reason"):
                            finish = _FINISH.get(choice["finish_reason"], "other")
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"{self.name} transport error: {type(exc).__name__}",
                provider=self.name,
                retryable=True,
            ) from exc
        except json.JSONDecodeError as exc:
            raise ProviderError(
                f"{self.name} sent an unreadable stream", provider=self.name, retryable=True
            ) from exc

        tool_calls = [self._tool_call(calls[index]) for index in sorted(calls)]
        yield ResponseDone(
            response=ChatResponse(
                content="".join(content),
                tool_calls=tool_calls,
                usage=usage,
                finish_reason="tool_calls" if tool_calls and finish == "other" else finish,
                provider=self.name,
                model=model,
            )
        )

    def _tool_call(self, slot: dict[str, str]) -> ToolCallRequest:
        try:
            arguments = json.loads(slot["arguments"] or "{}")
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "malformed tool arguments in model output", provider=self.name, retryable=True
            ) from exc
        return ToolCallRequest(
            id=slot["id"],
            name=slot["name"],
            arguments=arguments if isinstance(arguments, dict) else {},
        )

    # ----------------------------------------------------------- embeddings
    async def embed(
        self, model: str, texts: Sequence[str], *, dimensions: int | None = None
    ) -> EmbeddingResponse:
        body: dict[str, Any] = {"model": model, "input": list(texts)}
        if dimensions is not None and not self._compat_mode:
            body["dimensions"] = dimensions
        try:
            response = await self._client.post(
                self._embeddings_url(model), headers=self._headers(), json=body
            )
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"{self.name} transport error: {type(exc).__name__}",
                provider=self.name,
                retryable=True,
            ) from exc
        if response.status_code >= 400:
            raise self._status_error(response)
        data = response.json()
        rows = sorted(data["data"], key=lambda row: row["index"])
        return EmbeddingResponse(
            vectors=[row["embedding"] for row in rows],
            usage=Usage(input_tokens=int((data.get("usage") or {}).get("prompt_tokens", 0))),
            provider=self.name,
            model=data.get("model") or model,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _status_error(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        try:
            detail = str((response.json().get("error") or {}).get("message") or "")
        except (ValueError, AttributeError):
            detail = ""
        retry_after: float | None = None
        header = response.headers.get("retry-after")
        if header:
            try:
                retry_after = float(header)
            except ValueError:
                retry_after = None
        return ProviderError(
            f"{self.name} API error {status}: {detail[:300]}".rstrip(": "),
            provider=self.name,
            retryable=status in _RETRYABLE_STATUS or status >= 500,
            retry_after=retry_after,
            status=status,
        )


class AzureOpenAIProvider(OpenAIProvider):
    """Azure OpenAI: the model id is the *deployment* name."""

    name = "azure_openai"

    def __init__(
        self,
        *,
        api_key: str,
        endpoint: str,
        api_version: str,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(api_key=api_key, base_url=endpoint, timeout=timeout, client=client)
        self._api_version = api_version

    def _headers(self) -> dict[str, str]:
        return {"api-key": self._api_key}

    def _chat_url(self, model: str) -> str:
        return (
            f"{self._base_url}/openai/deployments/{model}/chat/completions"
            f"?api-version={self._api_version}"
        )

    def _embeddings_url(self, model: str) -> str:
        return (
            f"{self._base_url}/openai/deployments/{model}/embeddings"
            f"?api-version={self._api_version}"
        )


def to_openai_message(message: ChatMessage) -> dict[str, Any]:
    if message.role == MessageRole.TOOL:
        return {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
    converted: dict[str, Any] = {"role": message.role.value, "content": message.content}
    if message.role == MessageRole.ASSISTANT and message.tool_calls:
        converted["content"] = message.content or None
        converted["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    return converted
