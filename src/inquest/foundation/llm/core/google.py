"""Google Gemini driver. Protocol-driven over shared HTTP fetch."""

from __future__ import annotations

import httpx

from inquest.foundation.http.core.fetch import fetch
from inquest.foundation.llm.config import ResolvedLlm
from inquest.foundation.llm.core.model import ChatRole, CompletionRequest, CompletionResult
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

_GOOGLE_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"


class GoogleCompletionClient:
    """Gemini generateContent. System messages ride systemInstruction."""

    def __init__(self, resolved: ResolvedLlm, client: httpx.AsyncClient | None = None) -> None:
        self._resolved = resolved
        self._client = client or httpx.AsyncClient()
        self._base_url = resolved.endpoint or _GOOGLE_DEFAULT_BASE_URL

    @traced("llm.complete")
    @timed("llm.complete")
    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """POST one generateContent call. Message content never reaches the logs."""
        model = request.model or self._resolved.model
        if not model:
            logger.warning("llm completion refused provider=google reason=not_configured")
            raise NotConfiguredError("llm model is not configured")
        max_tokens = request.max_tokens or self._resolved.max_tokens
        temperature = (
            request.temperature if request.temperature is not None else self._resolved.temperature
        )
        logger.debug(
            "llm completion requested provider=google model=%s messages=%d tools=%d",
            model,
            len(request.messages),
            len(request.tools),
        )
        system_parts = [m.content for m in request.messages if m.role is ChatRole.SYSTEM]
        contents = [
            {
                "role": "model" if m.role is ChatRole.ASSISTANT else "user",
                "parts": [{"text": m.content}],
            }
            for m in request.messages
            if m.role is not ChatRole.SYSTEM
        ]
        body: dict[str, object] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": temperature},
        }
        if system_parts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        api_version = self._resolved.api_version or "v1beta"
        try:
            response = await fetch(
                self._client,
                "POST",
                f"{self._base_url}/{api_version}/models/{model}:generateContent",
                self._resolved.timeout_s,
                headers={"x-goog-api-key": self._api_key()},
                json=body,
            )
        except ResiliencyError:
            raise
        except Exception:
            logger.exception("llm completion fault provider=google model=%s", model)
            raise
        raise_for_llm_status(response, "google")
        result = _google_result(response.json(), model=model)
        logger.info(
            "llm completion completed provider=google model=%s input_tokens=%d output_tokens=%d",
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


def _google_result(payload: object, *, model: str) -> CompletionResult:
    """Parse a generateContent body. Blocked prompts fail closed; flagged parts return."""
    body = _as_dict(payload)
    candidates = _as_list(body.get("candidates")) if body is not None else None
    if body is None or candidates is None:
        raise ResiliencyError(FailureKind.UNAVAILABLE, "google malformed body")
    if not candidates:
        feedback = _as_dict(body.get("promptFeedback")) or {}
        blocked = _as_str(feedback.get("blockReason")) or "unknown"
        raise ResiliencyError(FailureKind.UNAVAILABLE, f"google prompt blocked: {blocked}")
    first = _as_dict(candidates[0]) or {}
    content = _as_dict(first.get("content")) or {}
    parts = _as_list(content.get("parts")) or []
    texts = [
        text for part in parts if (text := _as_str((_as_dict(part) or {}).get("text"))) is not None
    ]
    usage = _as_dict(body.get("usageMetadata")) or {}
    input_tokens = _as_int(usage.get("promptTokenCount"))
    output_tokens = _as_int(usage.get("candidatesTokenCount"))
    stop = _as_str(first.get("finishReason"))
    return CompletionResult(
        text="".join(texts),
        input_tokens=input_tokens or 0,
        output_tokens=output_tokens or 0,
        model=model,
        provider="google",
        stop_reason=stop or "",
    )


__all__ = ["GoogleCompletionClient"]
