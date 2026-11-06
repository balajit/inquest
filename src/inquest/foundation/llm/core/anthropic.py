"""Anthropic messages driver. Protocol-driven over shared HTTP fetch."""

from __future__ import annotations

import json

import httpx

from inquest.foundation.http.core.fetch import fetch
from inquest.foundation.llm.config import ResolvedLlm
from inquest.foundation.llm.core.model import (
    ChatMessage,
    ChatRole,
    CompletionRequest,
    CompletionResult,
    LlmTool,
    LlmToolCall,
)
from inquest.foundation.llm.core.openai import (
    _as_dict,
    _as_int,
    _as_list,
    _as_str,
    raise_for_llm_status,
)
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import FailureKind, NotConfiguredError, ResiliencyError
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_ANTHROPIC_DEFAULT_BASE_URL = "https://api.anthropic.com"


class AnthropicCompletionClient:
    """Anthropic messages API. System messages ride the top-level system field."""

    def __init__(self, resolved: ResolvedLlm, client: httpx.AsyncClient | None = None) -> None:
        self._resolved = resolved
        self._client = client or httpx.AsyncClient()
        self._base_url = resolved.endpoint or _ANTHROPIC_DEFAULT_BASE_URL

    @traced("llm.complete")
    @timed("llm.complete")
    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """POST one message. Message content never reaches the logs."""
        model = request.model or self._resolved.model
        if not model:
            logger.warning("llm completion refused provider=anthropic reason=not_configured")
            raise NotConfiguredError("llm model is not configured")
        max_tokens = request.max_tokens or self._resolved.max_tokens
        temperature = (
            request.temperature if request.temperature is not None else self._resolved.temperature
        )
        logger.debug(
            "llm completion requested provider=anthropic model=%s messages=%d tools=%d",
            model,
            len(request.messages),
            len(request.tools),
        )
        system_parts = [m.content for m in request.messages if m.role is ChatRole.SYSTEM]
        turns = anthropic_messages(
            tuple(m for m in request.messages if m.role is not ChatRole.SYSTEM)
        )
        body: dict[str, object] = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": turns,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        if request.tools:
            body["tools"] = _anthropic_tool_defs(request.tools)
            body["tool_choice"] = (
                {"type": "any"} if request.tool_choice == "required" else {"type": "auto"}
            )
        try:
            response = await fetch(
                self._client,
                "POST",
                f"{self._base_url}/v1/messages",
                self._resolved.timeout_s,
                headers={
                    "x-api-key": self._api_key(),
                    "anthropic-version": self._resolved.api_version or "2023-06-01",
                },
                json=body,
            )
        except ResiliencyError:
            raise
        except Exception:
            logger.exception("llm completion fault provider=anthropic model=%s", model)
            raise
        raise_for_llm_status(response, "anthropic")
        result = _anthropic_result(response.json(), model=model)
        logger.info(
            "llm completion completed provider=anthropic model=%s input_tokens=%d output_tokens=%d",
            model,
            result.input_tokens,
            result.output_tokens,
        )
        return result

    def _api_key(self) -> str:
        """Provider key. Empty fails closed before any I/O."""
        key = self._resolved.api_key.get_secret_value()
        if not key:
            raise NotConfiguredError("llm api key is not configured")
        return key


def anthropic_messages(
    messages: tuple[ChatMessage, ...],
) -> list[dict[str, object]]:
    """Map chat messages to the Anthropic wire shape.

    Plain turns stay as text. Assistant turns echo requested calls as
    tool_use blocks; consecutive tool turns merge into one user turn of
    tool_result blocks keyed by the answered call id.
    """
    turns: list[dict[str, object]] = []

    def _flush_text(role: str, text: str) -> None:
        if turns and turns[-1]["role"] == role and isinstance(turns[-1]["content"], str):
            turns[-1]["content"] = f"{turns[-1]['content']}\n\n{text}"
        else:
            turns.append({"role": role, "content": text})

    pending_results: list[dict[str, object]] = []

    def _flush_results() -> None:
        if pending_results:
            turns.append({"role": "user", "content": list(pending_results)})
            pending_results.clear()

    for message in messages:
        if message.role is ChatRole.TOOL:
            pending_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": message.call_id,
                    "content": message.content,
                }
            )
            continue
        _flush_results()
        if message.role is ChatRole.ASSISTANT and message.tool_calls:
            blocks: list[dict[str, object]] = [{"type": "text", "text": message.content}]
            for call in message.tool_calls:
                try:
                    tool_input: object = json.loads(call.arguments or "{}")
                except (json.JSONDecodeError, ValueError):
                    tool_input = {}
                if not isinstance(tool_input, dict):
                    tool_input = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.call_id,
                        "name": call.name,
                        "input": tool_input,
                    }
                )
            turns.append({"role": "assistant", "content": blocks})
        elif message.role is ChatRole.ASSISTANT:
            _flush_text("assistant", message.content)
        else:
            _flush_text("user", message.content)
    _flush_results()
    return turns


def _anthropic_tools(blocks: list[object]) -> tuple[LlmToolCall, ...]:
    """Parse Anthropic tool_use blocks. Empty when the model answered text."""
    calls: list[LlmToolCall] = []
    for block in blocks:
        entry = _as_dict(block) or {}
        if entry.get("type") != "tool_use":
            continue
        name = _as_str(entry.get("name")) or ""
        if not name:
            continue
        raw_input = entry.get("input")
        arguments = json.dumps(raw_input) if isinstance(raw_input, dict) else "{}"
        call_id = _as_str(entry.get("id")) or ""
        calls.append(LlmToolCall(name=name, arguments=arguments, call_id=call_id))
    return tuple(calls)


def _anthropic_result(payload: object, *, model: str) -> CompletionResult:
    """Parse an Anthropic messages body. Malformed bodies fail closed."""
    body = _as_dict(payload)
    blocks = _as_list(body.get("content")) if body is not None else None
    texts = [
        text
        for block in (blocks or [])
        if (text := _as_str((_as_dict(block) or {}).get("text"))) is not None
        and (_as_dict(block) or {}).get("type") == "text"
    ]
    usage = _as_dict(body.get("usage")) if body is not None else None
    if body is None or blocks is None:
        raise ResiliencyError(FailureKind.UNAVAILABLE, "anthropic malformed body")
    input_tokens = _as_int(usage.get("input_tokens")) if usage is not None else None
    output_tokens = _as_int(usage.get("output_tokens")) if usage is not None else None
    stop = _as_str(body.get("stop_reason"))
    return CompletionResult(
        text="".join(texts),
        input_tokens=input_tokens or 0,
        output_tokens=output_tokens or 0,
        model=model,
        provider="anthropic",
        stop_reason=stop or "",
        tool_calls=_anthropic_tools(blocks or []),
    )


def _anthropic_tool_defs(tools: tuple[LlmTool, ...]) -> list[dict[str, object]]:
    """Map tool definitions to the Anthropic wire shape. Schema only."""
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.parameters,
        }
        for tool in tools
    ]


__all__ = [
    "AnthropicCompletionClient",
    "_anthropic_tool_defs",
    "_anthropic_tools",
    "anthropic_messages",
]
