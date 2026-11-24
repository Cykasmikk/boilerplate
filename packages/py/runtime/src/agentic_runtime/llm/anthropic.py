"""Claude through the official Anthropic SDK.

One adapter serves four deployment surfaces; only the SDK client differs:

==================  ============================  =============================
provider name       SDK client                    auth
==================  ============================  =============================
anthropic           ``AsyncAnthropic``            ``ANTHROPIC_API_KEY``
anthropic_bedrock   ``AsyncAnthropicBedrockMantle``  AWS credential chain
anthropic_vertex    ``AsyncAnthropicVertex``      Google ADC
anthropic_foundry   ``AsyncAnthropicFoundry``     Foundry API key
==================  ============================  =============================

Design notes that matter for correctness on current Claude models:

* The assistant turn is stored and replayed as the raw content blocks the API
  returned (``provider_data``), so ``thinking`` blocks go back unchanged.
* No sampling parameters and no ``thinking`` parameter are sent: current models
  reject the former and default to adaptive thinking; depth is controlled with
  ``output_config.effort`` (``ANTHROPIC_EFFORT``).
* Structured output uses ``output_config.format``; forced ``tool_choice`` is
  never used because current models reject it.
* The SDK's own retries are disabled; ``ModelRoute`` retries uniformly.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import anthropic

from agentic_runtime.errors import ProviderError
from agentic_runtime.llm.base import BaseProvider
from agentic_runtime.llm.schema import strict_schema
from agentic_runtime.llm.types import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    FinishReason,
    ResponseDone,
    StreamEvent,
    TextDelta,
    ToolCallRequest,
    Usage,
)
from agentic_schemas.enums import MessageRole

_FINISH: dict[str, FinishReason] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "refusal": "refusal",
}
_RETRYABLE_STATUS = frozenset({408, 409, 429})


class AnthropicProvider(BaseProvider):
    def __init__(self, client: Any, *, name: str = "anthropic", effort: str = "") -> None:
        self._client = client
        self.name = name
        self._effort = effort
        # First party API only: partner endpoints may reject these request fields.
        self._first_party = name == "anthropic"

    # ------------------------------------------------------------- requests
    def _params(self, request: ChatRequest) -> dict[str, Any]:
        system, messages = to_anthropic_messages(request.messages, self.name)
        params: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "messages": messages,
        }
        if system:
            params["system"] = system
        if request.tools:
            params["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                    # Stream tool input as it is generated. The runtime validates
                    # every tool input against its schema before running it.
                    **({"eager_input_streaming": True} if self._first_party else {}),
                }
                for tool in request.tools
            ]
        output_config: dict[str, Any] = {}
        if self._effort:
            output_config["effort"] = self._effort
        if request.response_schema is not None:
            output_config["format"] = {
                "type": "json_schema",
                "schema": strict_schema(request.response_schema),
            }
        if output_config:
            params["output_config"] = output_config
        if self._first_party:
            # Automatic prompt caching: history is append only, so every step of
            # a run reuses the previous step's prefix.
            params["cache_control"] = {"type": "ephemeral"}
        return params

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        try:
            async with self._client.messages.stream(**self._params(request)) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(text=event.text)
                message = await stream.get_final_message()
        except ValueError as exc:
            # The SDK could not parse streamed tool input JSON at all.
            raise ProviderError(
                "malformed tool input in model output", provider=self.name, retryable=True
            ) from exc
        except anthropic.APIError as exc:
            raise self._map_error(exc) from exc
        yield ResponseDone(response=self._to_response(message))

    async def count_tokens(self, request: ChatRequest) -> int:
        params = self._params(request)
        allowed = {"model", "messages", "system", "tools"}
        try:
            result = await self._client.messages.count_tokens(
                **{key: value for key, value in params.items() if key in allowed}
            )
        except (anthropic.APIError, AttributeError):
            # Not every deployment surface exposes the endpoint; fall back to an estimate.
            return await super().count_tokens(request)
        return int(result.input_tokens)

    async def aclose(self) -> None:
        await self._client.close()

    # ------------------------------------------------------------ responses
    def _to_response(self, message: Any) -> ChatResponse:
        text_parts: list[str] = []
        tool_calls: list[ToolCallRequest] = []
        for block in message.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                arguments = block.input if isinstance(block.input, dict) else {}
                tool_calls.append(
                    ToolCallRequest(id=block.id, name=block.name, arguments=arguments)
                )
        usage = message.usage
        cached = (getattr(usage, "cache_creation_input_tokens", 0) or 0) + (
            getattr(usage, "cache_read_input_tokens", 0) or 0
        )
        return ChatResponse(
            content="".join(text_parts),
            tool_calls=tool_calls,
            usage=Usage(
                input_tokens=usage.input_tokens + cached, output_tokens=usage.output_tokens
            ),
            finish_reason=_FINISH.get(message.stop_reason or "", "other"),
            provider=self.name,
            model=message.model,
            # Exactly what the API returned, for an unchanged replay.
            provider_data={"provider": self.name, "content": message.to_dict()["content"]},
        )

    def _map_error(self, exc: anthropic.APIError) -> ProviderError:
        if isinstance(exc, anthropic.APIStatusError):
            status = exc.status_code
            retry_after: float | None = None
            header = exc.response.headers.get("retry-after")
            if header:
                try:
                    retry_after = float(header)
                except ValueError:
                    retry_after = None
            return ProviderError(
                f"Anthropic API error {status}: {exc.message}",
                provider=self.name,
                retryable=status in _RETRYABLE_STATUS or status >= 500,
                retry_after=retry_after,
                status=status,
            )
        # APIConnectionError, APITimeoutError and anything else transport level.
        return ProviderError(
            f"Anthropic connection error: {exc.message}", provider=self.name, retryable=True
        )


def to_anthropic_messages(
    messages: list[ChatMessage], provider: str
) -> tuple[str, list[dict[str, Any]]]:
    """Convert neutral messages to ``(system, messages)`` for the Messages API."""
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []
    for message in messages:
        if message.role == MessageRole.SYSTEM:
            if converted:
                converted.append({"role": "user", "content": f"[system notice]\n{message.content}"})
            else:
                system_parts.append(message.content)
        elif message.role == MessageRole.USER:
            converted.append({"role": "user", "content": message.content})
        elif message.role == MessageRole.ASSISTANT:
            blocks = _assistant_blocks(message, provider)
            if blocks:
                converted.append({"role": "assistant", "content": blocks})
        else:
            result: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id,
                "content": message.content,
            }
            if message.is_error:
                result["is_error"] = True
            previous = converted[-1] if converted else None
            # All results for one assistant turn go back in a single user message.
            if (
                previous is not None
                and previous["role"] == "user"
                and isinstance(previous["content"], list)
                and all(block.get("type") == "tool_result" for block in previous["content"])
            ):
                previous["content"].append(result)
            else:
                converted.append({"role": "user", "content": [result]})
    return "\n\n".join(part for part in system_parts if part), converted


def _assistant_blocks(message: ChatMessage, provider: str) -> list[dict[str, Any]]:
    data = message.provider_data
    if data and data.get("provider") == provider and isinstance(data.get("content"), list):
        return list(data["content"])
    blocks: list[dict[str, Any]] = []
    if message.content:
        blocks.append({"type": "text", "text": message.content})
    blocks += [
        {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        for call in message.tool_calls
    ]
    return blocks
