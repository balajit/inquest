"""LLM port fakes for consumer tests. Deterministic, no I/O."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from inquest.foundation.llm.core.model import (
    CompletionRequest,
    CompletionResult,
    LlmToolCall,
)
from inquest.foundation.llm.interface import LlmCompletionPort


class ScriptedLlmCompletion:
    """Completion port fake keyed by nothing. Records requests, replays text."""

    def __init__(
        self,
        text: str = "scripted completion",
        tool_calls: tuple[LlmToolCall, ...] = (),
    ) -> None:
        self._text = text
        self._tool_calls = tool_calls
        self.calls: list[CompletionRequest] = []

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """Record one request. Same text every call; token counts derive from it."""
        self.calls.append(request)
        words = len(self._text.split())
        return CompletionResult(
            text=self._text,
            input_tokens=sum(len(message.content.split()) for message in request.messages),
            output_tokens=words,
            model=request.model or "scripted",
            provider="scripted",
            stop_reason="stop",
            tool_calls=self._tool_calls,
        )


def assert_llm_completion_port_contract(make: Callable[[], LlmCompletionPort]) -> None:
    """Shared completion shape: typed result, deterministic replay, port holds."""

    async def _check() -> None:
        from inquest.foundation.llm.core.model import ChatMessage, ChatRole

        port = make()
        assert isinstance(port, LlmCompletionPort)
        request = CompletionRequest(
            messages=(ChatMessage(role=ChatRole.USER, content="why did checkout fail?"),)
        )
        first = await port.complete(request)
        assert isinstance(first, CompletionResult)
        assert first.text != ""
        assert first.input_tokens > 0
        second = await port.complete(request)
        assert second == first

    asyncio.run(_check())


__all__ = ["ScriptedLlmCompletion", "assert_llm_completion_port_contract"]
