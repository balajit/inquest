"""Foundation LLM tests: factory, protocol mapping, typed failures."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from inquest.foundation.llm.config import LlmConfig
from inquest.foundation.llm.core.anthropic import AnthropicCompletionClient
from inquest.foundation.llm.core.factory import build_llm_client
from inquest.foundation.llm.core.google import GoogleCompletionClient
from inquest.foundation.llm.core.model import ChatMessage, ChatRole, CompletionRequest
from inquest.foundation.llm.core.muse import MuseCompletionClient
from inquest.foundation.llm.core.openai import OpenAICompletionClient, llm_retry_after_s
from inquest.foundation.llm.interface import LlmCompletionPort
from inquest.foundation.resiliency import (
    AuthFailedError,
    FailureKind,
    NotConfiguredError,
    ResiliencyError,
)
from tests.doubles import ScriptedLlmCompletion, assert_llm_completion_port_contract


def _request(text: str = "why did checkout fail?") -> CompletionRequest:
    return CompletionRequest(
        messages=(ChatMessage(role=ChatRole.USER, content=text),),
    )


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def _client(
    handler: object, *, provider: str = "openai"
) -> tuple[LlmCompletionPort, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[operator]

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handle))
    config = LlmConfig(provider=provider, model="test-model", api_key="test-key")  # type: ignore[arg-type]
    return build_llm_client(config, http), seen


def _ok(body: object) -> httpx.Response:
    return httpx.Response(200, json=body)


def test_factory_builds_all_configured_providers() -> None:
    """Every named provider builds a port holder with no I/O."""
    for provider in ("openai", "anthropic", "google", "muse"):
        config = LlmConfig(provider=provider, model="m", api_key="k")  # type: ignore[arg-type]
        assert isinstance(build_llm_client(config), LlmCompletionPort)


def test_factory_refuses_without_key() -> None:
    """Empty key fails closed at build, before any request exists."""
    config = LlmConfig(provider="openai", model="m")
    with pytest.raises(NotConfiguredError):
        build_llm_client(config)


def test_complete_refuses_without_model() -> None:
    """Empty config model and no override fails closed at call time."""

    async def scenario() -> None:
        config = LlmConfig(provider="openai", api_key="k")
        client = OpenAICompletionClient(config)
        with pytest.raises(NotConfiguredError):
            await client.complete(_request())

    _run(scenario())


def test_contract_holds_for_scripted() -> None:
    """Shared completion shape passes for the scripted fake."""
    assert_llm_completion_port_contract(ScriptedLlmCompletion)


def test_openai_maps_body_and_result() -> None:
    """OpenAI wire shape round-trips text plus token counts."""

    async def scenario() -> None:
        client, seen = _client(
            lambda request: _ok(
                {
                    "choices": [
                        {
                            "message": {"content": "checkout timed out"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                }
            )
        )
        result = await client.complete(_request())
        assert result.text == "checkout timed out"
        assert (result.input_tokens, result.output_tokens) == (12, 3)
        assert result.provider == "openai"
        assert result.stop_reason == "stop"
        body = json.loads(seen[0].content.decode())
        assert body["model"] == "test-model"
        assert body["messages"] == [{"role": "user", "content": "why did checkout fail?"}]
        assert body["max_tokens"] == 1024

    _run(scenario())


def test_anthropic_moves_system_top_level() -> None:
    """System messages ride the top-level system field, not the turns."""

    async def scenario() -> None:
        client, seen = _client(
            lambda request: _ok(
                {
                    "content": [{"type": "text", "text": "annotated"}],
                    "usage": {"input_tokens": 9, "output_tokens": 2},
                    "stop_reason": "end_turn",
                }
            ),
            provider="anthropic",
        )
        assert isinstance(client, AnthropicCompletionClient)
        request = CompletionRequest(
            messages=(
                ChatMessage(role=ChatRole.SYSTEM, content="you triage"),
                ChatMessage(role=ChatRole.USER, content="why?"),
            )
        )
        result = await client.complete(request)
        assert result.text == "annotated"
        assert (result.input_tokens, result.output_tokens) == (9, 2)
        body = json.loads(seen[0].content.decode())
        assert body["system"] == "you triage"
        assert body["messages"] == [{"role": "user", "content": "why?"}]

    _run(scenario())


def test_google_maps_roles_and_usage() -> None:
    """Assistant turns become model parts; usage rides usageMetadata."""

    async def scenario() -> None:
        client, seen = _client(
            lambda request: _ok(
                {
                    "candidates": [
                        {
                            "content": {"parts": [{"text": "graded"}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 1},
                }
            ),
            provider="google",
        )
        assert isinstance(client, GoogleCompletionClient)
        request = CompletionRequest(
            messages=(
                ChatMessage(role=ChatRole.USER, content="why?"),
                ChatMessage(role=ChatRole.ASSISTANT, content="because"),
            )
        )
        result = await client.complete(request)
        assert result.text == "graded"
        assert (result.input_tokens, result.output_tokens) == (7, 1)
        body = json.loads(seen[0].content.decode())
        assert [part["role"] for part in body["contents"]] == ["user", "model"]

    _run(scenario())


def test_muse_reuses_openai_shape_on_meta_endpoint() -> None:
    """Muse posts chat completions to the Meta endpoint, mapping shared."""

    async def scenario() -> None:
        client, seen = _client(
            lambda request: _ok(
                {
                    "choices": [{"message": {"content": "spun"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1},
                }
            ),
            provider="muse",
        )
        assert isinstance(client, MuseCompletionClient)
        result = await client.complete(_request())
        assert result.text == "spun"
        assert result.provider == "muse"
        assert seen[0].url.host == "api.meta.ai"

    _run(scenario())


def test_statuses_map_to_typed_failures() -> None:
    """401 never retries, 429 carries the hint, 5xx and shapes stay retryable."""

    async def scenario() -> None:
        def unauthorized(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={})

        client, _ = _client(unauthorized)
        with pytest.raises(AuthFailedError):
            await client.complete(_request())

        def throttled(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"retry-after": "3"}, json={})

        throttled_client, _ = _client(throttled)
        try:
            await throttled_client.complete(_request())
            raise AssertionError("expected throttled failure")
        except ResiliencyError as exc:
            assert exc.kind is FailureKind.RATE_LIMITED
            assert exc.retry_after_s == 3.0

        def broken(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={})

        broken_client, _ = _client(broken)
        try:
            await broken_client.complete(_request())
            raise AssertionError("expected unavailable failure")
        except ResiliencyError as exc:
            assert exc.kind is FailureKind.UNAVAILABLE

        def bad_shape(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={})

        shaped_client, _ = _client(bad_shape)
        with pytest.raises(NotConfiguredError):
            await shaped_client.complete(_request())

        def garbage(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"unexpected": True})

        garbage_client, _ = _client(garbage)
        try:
            await garbage_client.complete(_request())
            raise AssertionError("expected malformed failure")
        except ResiliencyError as exc:
            assert exc.kind is FailureKind.UNAVAILABLE

    _run(scenario())


def test_retry_after_parsing() -> None:
    """Absent, invalid, and negative hints all read as no hint."""
    assert llm_retry_after_s(httpx.Response(429, headers={"retry-after": "2"})) == 2.0
    assert llm_retry_after_s(httpx.Response(429, headers={"retry-after": "soon"})) is None
    assert llm_retry_after_s(httpx.Response(429, headers={"retry-after": "-1"})) is None
    assert llm_retry_after_s(httpx.Response(429)) is None
