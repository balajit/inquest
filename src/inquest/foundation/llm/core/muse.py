"""Muse driver. Meta Model API is OpenAI-compatible: same mapping, own endpoint."""

from __future__ import annotations

import httpx

from inquest.foundation.http.core.fetch import fetch
from inquest.foundation.llm.config import ResolvedLlm
from inquest.foundation.llm.core.model import CompletionRequest, CompletionResult
from inquest.foundation.llm.core.openai import (
    openai_messages,
    openai_result,
    openai_tools,
    raise_for_llm_status,
)
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import NotConfiguredError, ResiliencyError
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MUSE_DEFAULT_BASE_URL = "https://api.meta.ai/v1"


class MuseCompletionClient:
    """Muse Spark over Model API. OpenAI chat-completions shape, Meta endpoint."""

    def __init__(self, resolved: ResolvedLlm, client: httpx.AsyncClient | None = None) -> None:
        self._resolved = resolved
        self._client = client or httpx.AsyncClient()
        self._base_url = resolved.endpoint or _MUSE_DEFAULT_BASE_URL

    @traced("llm.complete")
    @timed("llm.complete")
    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """POST one chat completion. Message content never reaches the logs."""
        model = request.model or self._resolved.model
        if not model:
            logger.warning("llm completion refused provider=muse reason=not_configured")
            raise NotConfiguredError("llm model is not configured")
        max_tokens = request.max_tokens or self._resolved.max_tokens
        temperature = (
            request.temperature if request.temperature is not None else self._resolved.temperature
        )
        logger.debug(
            "llm completion requested provider=muse model=%s messages=%d tools=%d",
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
            logger.exception("llm completion fault provider=muse model=%s", model)
            raise
        raise_for_llm_status(response, "muse")
        result = openai_result(response.json(), provider="muse", model=model)
        logger.info(
            "llm completion completed provider=muse model=%s input_tokens=%d output_tokens=%d",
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


__all__ = ["MuseCompletionClient"]
