"""LLM completion. Protocol-driven drivers over shared HTTP fetch."""

from inquest.foundation.llm.config import LlmConfig
from inquest.foundation.llm.core.anthropic import AnthropicCompletionClient
from inquest.foundation.llm.core.azure import AzureCompletionClient
from inquest.foundation.llm.core.factory import build_llm_client
from inquest.foundation.llm.core.google import GoogleCompletionClient
from inquest.foundation.llm.core.model import (
    ChatMessage,
    ChatRole,
    CompletionRequest,
    CompletionResult,
)
from inquest.foundation.llm.core.muse import MuseCompletionClient
from inquest.foundation.llm.core.openai import OpenAICompletionClient
from inquest.foundation.llm.interface import LlmCompletionPort

__all__ = [
    "AnthropicCompletionClient",
    "AzureCompletionClient",
    "ChatMessage",
    "ChatRole",
    "CompletionRequest",
    "CompletionResult",
    "GoogleCompletionClient",
    "LlmCompletionPort",
    "LlmConfig",
    "MuseCompletionClient",
    "OpenAICompletionClient",
    "build_llm_client",
]
