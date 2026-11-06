"""Azure OpenAI chat-completions driver. Protocol-driven over shared HTTP fetch.

Azure serves the OpenAI chat shape at a per-deployment URL: the deployment
name rides the path and the `api-key` header carries the key, with the
`api-version` query pinning the wire contract. Body parsing and the status
taxonomy reuse the shared OpenAI helpers; only the URL and header differ.
"""

from __future__ import annotations

from urllib.parse import quote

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


class AzureCompletionClient:
    """Azure OpenAI chat completions over shared fetch. Deployment is the model."""

    def __init__(self, resolved: ResolvedLlm, client: httpx.AsyncClient | None = None) -> None:
        self._resolved = resolved
        self._client = client or httpx.AsyncClient()

    @traced("llm.complete")
    @timed("llm.complete")
    async def complete(self, request: CompletionRequest) -> CompletionResult:
        """POST one chat completion to the deployment URL. Content never reaches logs."""
        endpoint = self._resolved.endpoint.rstrip("/")
        deployment = self._resolved.deployment
        if not endpoint or not deployment:
            logger.warning("llm completion refused provider=azure reason=not_configured")
            raise NotConfiguredError("llm azure endpoint or deployment is not configured")
        model = request.model or self._resolved.model
        if not model:
            logger.warning("llm completion refused provider=azure reason=not_configured")
            raise NotConfiguredError("llm model is not configured")
        max_tokens = request.max_tokens or self._resolved.max_tokens
        temperature = (
            request.temperature if request.temperature is not None else self._resolved.temperature
        )
        logger.debug(
            "llm completion requested provider=azure model=%s messages=%d tools=%d",
            model,
            len(request.messages),
            len(request.tools),
        )
        api_version = quote(self._resolved.api_version, safe="")
        url = (
            f"{endpoint}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
        )
        body: dict[str, object] = {
            "model": deployment,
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
                url,
                self._resolved.timeout_s,
                headers={"api-key": self._api_key()},
                json=body,
            )
        except ResiliencyError:
            raise
        except Exception:
            logger.exception("llm completion fault provider=azure model=%s", model)
            raise
        raise_for_llm_status(response, "azure")
        result = openai_result(response.json(), provider="azure", model=model)
        logger.info(
            "llm completion completed provider=azure model=%s input_tokens=%d output_tokens=%d",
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


__all__ = ["AzureCompletionClient"]
