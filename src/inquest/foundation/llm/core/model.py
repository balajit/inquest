"""LLM completion values. Frozen; requests and results never shared across ports."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ChatRole(StrEnum):
    """Closed message-role vocabulary. Text only; no multimodal parts."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class ChatMessage(BaseModel):
    """One text message. Roles map per provider at the driver edge."""

    model_config = ConfigDict(frozen=True)

    role: ChatRole = Field(description="Message role.")
    content: str = Field(min_length=1, description="Message text, never logged.")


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


class CompletionResult(BaseModel):
    """One completion answer. Token counts feed the retrieval ledger at call sites."""

    model_config = ConfigDict(frozen=True)

    text: str = Field(default="", description="Completion text, possibly empty on stop.")
    input_tokens: int = Field(default=0, ge=0, description="Prompt tokens billed.")
    output_tokens: int = Field(default=0, ge=0, description="Completion tokens billed.")
    model: str = Field(default="", description="Model id that answered.")
    provider: str = Field(default="", description="Driver name that answered.")
    stop_reason: str = Field(default="", description="Provider stop reason, verbatim.")


__all__ = [
    "ChatMessage",
    "ChatRole",
    "CompletionRequest",
    "CompletionResult",
]
