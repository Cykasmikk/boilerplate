"""Amazon Bedrock through the Converse API (any Bedrock model family).

For Claude on Bedrock prefer the ``anthropic_bedrock`` provider, which uses the
Anthropic SDK and replays thinking blocks faithfully. This adapter covers the
other model families (Nova, Llama, Mistral, ...) and Bedrock embedding models.

boto3 is synchronous, so calls run in a worker thread and streamed events are
handed back to the event loop through a queue.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from agentic_runtime.errors import ProviderError
from agentic_runtime.llm.base import BaseProvider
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
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "guardrail_intervened": "refusal",
    "content_filtered": "refusal",
}
_RETRYABLE_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "InternalServerException",
        "ModelTimeoutException",
        "ModelNotReadyException",
    }
)
_DONE = object()


class BedrockProvider(BaseProvider):
    name = "bedrock"

    def __init__(self, client: Any) -> None:
        self._client = client

    @classmethod
    def from_region(cls, region: str, *, timeout: float = 120.0) -> BedrockProvider:
        import boto3
        from botocore.config import Config

        config = Config(  # type: ignore[no-untyped-call]
            read_timeout=timeout, connect_timeout=10, retries={"max_attempts": 1}
        )
        client = boto3.client(  # type: ignore[no-untyped-call]
            "bedrock-runtime", region_name=region or None, config=config
        )
        return cls(client)

    def _params(self, request: ChatRequest) -> dict[str, Any]:
        system, messages = to_converse_messages(request.messages)
        if request.response_schema is not None:
            system.append(
                {
                    "text": "Your final answer must be a single JSON object that conforms to "
                    f"this JSON schema, with no other text:\n{json.dumps(request.response_schema)}"
                }
            )
        inference: dict[str, Any] = {"maxTokens": request.max_output_tokens}
        if request.temperature is not None:
            inference["temperature"] = request.temperature
        params: dict[str, Any] = {
            "modelId": request.model,
            "messages": messages,
            "inferenceConfig": inference,
        }
        if system:
            params["system"] = system
        if request.tools:
            params["toolConfig"] = {
                "tools": [
                    {
                        "toolSpec": {
                            "name": tool.name,
                            "description": tool.description,
                            "inputSchema": {"json": tool.input_schema},
                        }
                    }
                    for tool in request.tools
                ]
            }
        return params

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Any] = asyncio.Queue()
        params = self._params(request)

        def pump() -> None:
            try:
                for event in self._client.converse_stream(**params)["stream"]:
                    loop.call_soon_threadsafe(queue.put_nowait, event)
            except Exception as exc:  # forwarded to the consumer and mapped there
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, _DONE)

        worker = loop.run_in_executor(None, pump)
        text: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage = Usage()
        finish: FinishReason = "other"
        try:
            while (event := await queue.get()) is not _DONE:
                if isinstance(event, Exception):
                    raise self._map_error(event) from event
                if "contentBlockStart" in event:
                    start = event["contentBlockStart"]
                    tool_use = start.get("start", {}).get("toolUse")
                    if tool_use:
                        calls[start["contentBlockIndex"]] = {
                            "id": tool_use["toolUseId"],
                            "name": tool_use["name"],
                            "arguments": "",
                        }
                elif "contentBlockDelta" in event:
                    block = event["contentBlockDelta"]
                    delta = block.get("delta", {})
                    if "text" in delta:
                        text.append(delta["text"])
                        yield TextDelta(text=delta["text"])
                    elif "toolUse" in delta:
                        calls[block["contentBlockIndex"]]["arguments"] += delta["toolUse"].get(
                            "input", ""
                        )
                elif "messageStop" in event:
                    finish = _FINISH.get(event["messageStop"].get("stopReason", ""), "other")
                elif "metadata" in event:
                    raw = event["metadata"].get("usage", {})
                    usage = Usage(
                        input_tokens=int(raw.get("inputTokens", 0)),
                        output_tokens=int(raw.get("outputTokens", 0)),
                    )
        finally:
            await worker
        tool_calls = []
        for index in sorted(calls):
            try:
                arguments = json.loads(calls[index]["arguments"] or "{}")
            except json.JSONDecodeError as exc:
                raise ProviderError(
                    "malformed tool arguments in model output", provider=self.name, retryable=True
                ) from exc
            tool_calls.append(
                ToolCallRequest(
                    id=calls[index]["id"], name=calls[index]["name"], arguments=arguments
                )
            )
        yield ResponseDone(
            response=ChatResponse(
                content="".join(text),
                tool_calls=tool_calls,
                usage=usage,
                finish_reason=finish,
                provider=self.name,
                model=request.model,
            )
        )

    async def embed(
        self, model: str, texts: Sequence[str], *, dimensions: int | None = None
    ) -> EmbeddingResponse:
        def invoke(body: dict[str, Any]) -> dict[str, Any]:
            response = self._client.invoke_model(modelId=model, body=json.dumps(body))
            parsed: dict[str, Any] = json.loads(response["body"].read())
            return parsed

        vectors: list[list[float]] = []
        tokens = 0
        body: dict[str, Any]
        try:
            if model.startswith("cohere."):
                body = {"texts": list(texts), "input_type": "search_document"}
                vectors = (await asyncio.to_thread(invoke, body))["embeddings"]
            else:
                for text in texts:
                    body = {"inputText": text, "normalize": True}
                    if dimensions is not None:
                        body["dimensions"] = dimensions
                    result = await asyncio.to_thread(invoke, body)
                    vectors.append(result["embedding"])
                    tokens += int(result.get("inputTextTokenCount", 0))
        except (ClientError, BotoCoreError) as exc:
            raise self._map_error(exc) from exc
        return EmbeddingResponse(
            vectors=vectors, usage=Usage(input_tokens=tokens), provider=self.name, model=model
        )

    def _map_error(self, exc: Exception) -> ProviderError:
        if isinstance(exc, ProviderError):
            return exc
        if isinstance(exc, ClientError):
            error = exc.response.get("Error", {})
            code = str(error.get("Code", "Unknown"))
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            return ProviderError(
                f"Bedrock error {code}: {str(error.get('Message', ''))[:300]}",
                provider=self.name,
                retryable=code in _RETRYABLE_CODES,
                status=status,
            )
        return ProviderError(
            f"Bedrock transport error: {type(exc).__name__}", provider=self.name, retryable=True
        )


def to_converse_messages(
    messages: list[ChatMessage],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    system: list[dict[str, Any]] = []
    converted: list[dict[str, Any]] = []

    def append(role: str, block: dict[str, Any]) -> None:
        # Converse requires strictly alternating roles; merge neighbours.
        if converted and converted[-1]["role"] == role:
            converted[-1]["content"].append(block)
        else:
            converted.append({"role": role, "content": [block]})

    for message in messages:
        if message.role == MessageRole.SYSTEM:
            if converted:
                append("user", {"text": f"[system notice]\n{message.content}"})
            else:
                system.append({"text": message.content})
        elif message.role == MessageRole.USER:
            append("user", {"text": message.content})
        elif message.role == MessageRole.ASSISTANT:
            if message.content:
                append("assistant", {"text": message.content})
            for call in message.tool_calls:
                append(
                    "assistant",
                    {"toolUse": {"toolUseId": call.id, "name": call.name, "input": call.arguments}},
                )
        else:
            append(
                "user",
                {
                    "toolResult": {
                        "toolUseId": message.tool_call_id,
                        "content": [{"text": message.content}],
                        "status": "error" if message.is_error else "success",
                    }
                },
            )
    return system, converted
