"""Provider neutral request and response types."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from agentic_schemas.enums import MessageRole

FinishReason = Literal["stop", "tool_calls", "length", "refusal", "other"]


class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any]


class ToolCallRequest(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ChatMessage(BaseModel):
    role: MessageRole
    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    #: For ``role == tool``: the call this message answers.
    tool_call_id: str | None = None
    is_error: bool = False
    #: Opaque provider state needed for a faithful replay (for example Claude
    #: thinking blocks). Only replayed to the provider that produced it and
    #: only inside the run that produced it; see ``AgentRunner``.
    provider_data: dict[str, Any] | None = None

    @classmethod
    def system(cls, content: str) -> ChatMessage:
        return cls(role=MessageRole.SYSTEM, content=content)

    @classmethod
    def user(cls, content: str) -> ChatMessage:
        return cls(role=MessageRole.USER, content=content)

    @classmethod
    def assistant(
        cls, content: str = "", tool_calls: list[ToolCallRequest] | None = None
    ) -> ChatMessage:
        return cls(role=MessageRole.ASSISTANT, content=content, tool_calls=tool_calls or [])

    @classmethod
    def tool(cls, tool_call_id: str, content: str, *, is_error: bool = False) -> ChatMessage:
        return cls(
            role=MessageRole.TOOL, content=content, tool_call_id=tool_call_id, is_error=is_error
        )


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


class ChatRequest(BaseModel):
    #: Concrete model id. Filled in by the model route for each fallback target.
    model: str = ""
    messages: list[ChatMessage]
    tools: list[ToolSpec] = Field(default_factory=list)
    max_output_tokens: int = 16_000
    #: Only sent to providers and models that accept sampling parameters.
    temperature: float | None = None
    #: JSON schema the final answer must satisfy (structured output).
    response_schema: dict[str, Any] | None = None
    response_schema_name: str = "response"


class ChatResponse(BaseModel):
    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    finish_reason: FinishReason = "stop"
    provider: str = ""
    model: str = ""
    provider_data: dict[str, Any] | None = None

    def to_message(self) -> ChatMessage:
        return ChatMessage(
            role=MessageRole.ASSISTANT,
            content=self.content,
            tool_calls=self.tool_calls,
            provider_data=self.provider_data,
        )


class TextDelta(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ResponseDone(BaseModel):
    type: Literal["done"] = "done"
    response: ChatResponse


StreamEvent = TextDelta | ResponseDone


class EmbeddingResponse(BaseModel):
    vectors: list[list[float]]
    usage: Usage = Field(default_factory=Usage)
    provider: str = ""
    model: str = ""
