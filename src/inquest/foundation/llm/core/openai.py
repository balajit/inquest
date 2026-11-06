"""OpenAI chat-completions driver. Protocol-driven over shared HTTP fetch.

The status taxonomy and retry-hint helpers here are provider-independent and
reused by every driver; only the body and response shapes differ per provider.
"""

from __future__ import annotations

import httpx

from inquest.foundation.http.core.fetch import fetch
from inquest.foundation.llm.config import ResolvedLlm
from inquest.foundation.llm.core.model import (
    ChatMessage,
    CompletionRequest,
    CompletionResult,
    LlmTool,
    LlmToolCall,
)
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import (
    AuthFailedError,
    FailureKind,
    NotConfiguredError,
    ResiliencyError,
)
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"


def llm_retry_after_s(response: httpx.Response) -> float | None:
    """First-party delay hint capped by callers. None when absent or invalid."""
    raw = response.headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    if seconds < 0:
        return None
    return seconds


def raise_for_llm_status(response: httpx.Response, provider: str) -> None:
    """Map provider HTTP statuses to the typed failure taxonomy. Fail-closed."""
    status = response.status_code
    if status < 400:
        return
    if status in (401, 403):
        raise AuthFailedError(f"{provider} refused credentials")
    if status == 429:
        raise ResiliencyError(FailureKind.RATE_LIMITED, f"{provider} throttled").with_retry_after(
            llm_retry_after_s(response) or 0
        )
    if status in (400, 404, 422):
        raise NotConfiguredError(f"{provider} rejected the request shape")
    if status == 408 or status >= 500:
        raise ResiliencyError(FailureKind.UNAVAILABLE, f"{provider} status {status}")
    raise NotConfiguredError(f"{provider} status {status}")


def _as_dict(value: object) -> dict[str, object] | None:
    """Narrow unknown JSON to a string-keyed mapping. None when not a mapping."""
    return value if isinstance(value, dict) else None


def _as_list(value: object) -> list[object] | None:
    """Narrow unknown JSON to a list. None when not a list."""
    return value if isinstance(value, list) else None


def _as_str(value: object) -> str | None:
    """Narrow unknown JSON to text. None when not text."""
    return value if isinstance(value, str) else None


def _as_int(value: object) -> int | None:
    """Narrow unknown JSON to an integer count. Booleans are not counts."""
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def openai_messages(messages: tuple[ChatMessage, ...]) -> list[dict[str, object]]:
    """Map chat messages to the OpenAI-compatible wire shape.

    Assistant turns echo their requested tool calls; tool turns carry the
    answered call id. Without both, providers reject multi-turn tool history.
    """
    mapped: list[dict[str, object]] = []
    for message in messages:
        entry: dict[str, object] = {"role": message.role.value, "content": message.content}
        if message.tool_calls:
            entry["tool_calls"] = [
                {
                    "id": call.call_id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in message.tool_calls
            ]
        if message.call_id:
            entry["tool_call_id"] = message.call_id
        mapped.append(entry)
    return mapped


def openai_tools(tools: tuple[LlmTool, ...]) -> list[dict[str, object]]:
    """Map tool definitions to the OpenAI-compatible wire shape. Schema only."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]


def openai_tool_calls(message: dict[str, object] | None) -> tuple[LlmToolCall, ...]:
    """Parse OpenAI-compatible tool calls. Empty when the model answered text."""
    if message is None:
        return ()
    raw_calls = _as_list(message.get("tool_calls")) or []
    calls: list[LlmToolCall] = []
    for raw in raw_calls:
        entry = _as_dict(raw) or {}
        function = _as_dict(entry.get("function")) or {}
        name = _as_str(function.get("name")) or ""
        arguments = _as_str(function.get("arguments")) or "{}"
        if not name:
            continue
        call_id = _as_str(entry.get("id")) or ""
        calls.append(LlmToolCall(name=name, arguments=arguments, call_id=call_id))
    return tuple(calls)


def openai_result(payload: object, *, provider: str, model: str) -> CompletionResult:
    """Parse an OpenAI-compatible chat-completion body. Malformed bodies fail closed."""
    body = _as_dict(payload)
    choices = _as_list(body.get("choices")) if body is not None else None
    first = _as_dict(choices[0]) if choices else None
    message = _as_dict(first.get("message")) if first is not None else None
    text = _as_str(message.get("content")) if message is not None else None
    usage = _as_dict(body.get("usage")) if body is not None else None
    if first is None or (text is None and not openai_tool_calls(message)):
        raise ResiliencyError(FailureKind.UNAVAILABLE, f"{provider} malformed body")
    input_tokens = _as_int(usage.get("prompt_tokens")) if usage is not None else None
    output_tokens = _as_int(usage.get("completion_tokens")) if usage is not None else None
    stop = _as_str(first.get("finish_reason"))
    return CompletionResult(
        text=text or "",
        input_tokens=input_tokens or 0,
        output_tokens=output_tokens or 0,
        model=model,
        provider=provider,
        stop_reason=stop or "",
        tool_calls=openai_tool_calls(message),
    )


class OpenAICompletionClient:
    """OpenAI chat completions over shared fetch. Timeouts and statuses are typed."""

    def __init__(self, resolved: ResolvedLlm, client: httpx.AsyncClient | None = None) -> None:
        self._resolved = resolved
        self._client = client or httpx.AsyncClient()
        self._base_url = resolved.endpoint or _OPENAI_DEFAULT_BASE_URL

    @traced("llm.complete")
    @timed("llm.complete")
    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """POST one chat completion. Message content never reaches the logs."""
        model = request.model or self._resolved.model
        if not model:
            logger.warning("llm completion refused provider=openai reason=not_configured")
            raise NotConfiguredError("llm model is not configured")
        max_tokens = request.max_tokens or self._resolved.max_tokens
        temperature = (
            request.temperature if request.temperature is not None else self._resolved.temperature
        )
        logger.debug(
            "llm completion requested provider=openai model=%s messages=%d tools=%d",
            model,
            len(request.messages),
            len(request.tools),
        )
        body: dict[str, object] = {
            "model": model,
            "messages": openai_messages(request.messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if request.tools:
            body["tools"] = openai_tools(request.tools)
            body["tool_choice"] = request.tool_choice
        try:
            response = await fetch(
                self._client,
                "POST",
                f"{self._base_url}/chat/completions",
                self._resolved.timeout_s,
                headers={"authorization": f"Bearer {self._api_key()}"},
                json=body,
            )
        except ResiliencyError:
            raise
        except Exception:
            logger.exception("llm completion fault provider=openai model=%s", model)
            raise
        raise_for_llm_status(response, "openai")
        result = openai_result(response.json(), provider="openai", model=model)
        logger.info(
            "llm completion completed provider=openai model=%s input_tokens=%d output_tokens=%d",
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


__all__ = [
    "OpenAICompletionClient",
    "llm_retry_after_s",
    "openai_messages",
    "openai_result",
    "openai_tool_calls",
    "openai_tools",
    "raise_for_llm_status",
]
