"""Completion drivers, construction, and shared provider-HTTP discipline."""

from inquest.foundation.llm.core.anthropic import AnthropicCompletionClient
from inquest.foundation.llm.core.factory import build_llm_client
from inquest.foundation.llm.core.google import GoogleCompletionClient
from inquest.foundation.llm.core.model import (
    ChatMessage,
    ChatRole,
    CompletionRequest,
    CompletionResult,
)
from inquest.foundation.llm.core.muse import MuseCompletionClient
from inquest.foundation.llm.core.openai import (
    OpenAICompletionClient,
    llm_retry_after_s,
    openai_messages,
    openai_result,
    raise_for_llm_status,
)

__all__ = [
    "AnthropicCompletionClient",
    "ChatMessage",
    "ChatRole",
    "CompletionRequest",
    "CompletionResult",
    "GoogleCompletionClient",
    "MuseCompletionClient",
    "OpenAICompletionClient",
    "build_llm_client",
    "llm_retry_after_s",
    "openai_messages",
    "openai_result",
    "raise_for_llm_status",
]
