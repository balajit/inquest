"""Defines the completion pattern. One port, driver per provider.

Callers program to LlmCompletionPort and never name a provider; the factory
reads config.provider and constructs the matching driver. Tests inject
ScriptedLlmCompletion from tests.doubles instead.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from inquest.foundation.llm.core.model import CompletionRequest, CompletionResult


@runtime_checkable
class LlmCompletionPort(Protocol):
    """Complete text. Verbatim messages in, typed completion out, failures typed."""

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """Return the completion; raise typed failures, never model-text errors."""
        ...


__all__ = ["LlmCompletionPort"]
