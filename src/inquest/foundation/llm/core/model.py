"""LLM completion values. Frozen; requests and results never shared across ports."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ChatRole(StrEnum):
    """Closed message-role vocabulary. Text only; no multimodal parts."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class LlmToolCall(BaseModel):
    """One model-requested function invocation. Arguments are JSON text."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Function name the model chose.")
    arguments: str = Field(default="{}", description="JSON arguments for the function.")
    call_id: str = Field(default="", description="Provider call id; empty when absent.")


class ChatMessage(BaseModel):
    """One text message. Roles map per provider at the driver edge."""

    model_config = ConfigDict(frozen=True)

    role: ChatRole = Field(description="Message role.")
    content: str = Field(min_length=1, description="Message text, never logged.")
    tool_calls: tuple[LlmToolCall, ...] = Field(
        default=(), description="Assistant turn's requested calls; empty otherwise."
    )
    call_id: str = Field(default="", description="Tool turn's answered call id; empty otherwise.")


class LlmTool(BaseModel):
    """One callable function the model may invoke. Schema only, never estate data."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Function name the model calls.")
    description: str = Field(default="", description="What the function does.")
    parameters: dict[str, object] = Field(
        default_factory=dict, description="JSON schema for the function arguments."
    )


class CompletionRequest(BaseModel):
    """One completion ask. Messages in, provider and model from config unless pinned."""

    model_config = ConfigDict(frozen=True)

    messages: tuple[ChatMessage, ...] = Field(
        min_length=1, description="Ordered conversation, system first by convention."
    )
    max_tokens: int | None = Field(
        default=None, gt=1, description="Completion ceiling; None takes the instance default."
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="Sampling temperature override; None takes the instance default.",
    )
    model: str | None = Field(
        default=None, description="Model override; None takes the config model."
    )
    tools: tuple[LlmTool, ...] = Field(
        default=(), description="Functions the model may call; empty means text only."
    )
    tool_choice: str = Field(
        default="auto", description="auto, required, or none; required forces one tool call."
    )


class CompletionResult(BaseModel):
    """One completion answer. Token counts feed the retrieval ledger at call sites."""

    model_config = ConfigDict(frozen=True)

    text: str = Field(default="", description="Completion text, possibly empty on stop.")
    input_tokens: int = Field(default=0, ge=0, description="Prompt tokens billed.")
    output_tokens: int = Field(default=0, ge=0, description="Completion tokens billed.")
    model: str = Field(default="", description="Model id that answered.")
    provider: str = Field(default="", description="Driver name that answered.")
    stop_reason: str = Field(default="", description="Provider stop reason, verbatim.")
    tool_calls: tuple[LlmToolCall, ...] = Field(
        default=(), description="Function invocations the model requested."
    )


__all__ = [
    "ChatMessage",
    "ChatRole",
    "CompletionRequest",
    "CompletionResult",
    "LlmTool",
    "LlmToolCall",
]
