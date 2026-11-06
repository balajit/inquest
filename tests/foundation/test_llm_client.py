"""Foundation LLM tests: factory, protocol mapping, typed failures."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from inquest.foundation.llm.config import LlmConfig, ResolvedLlm
from inquest.foundation.llm.core.anthropic import AnthropicCompletionClient
from inquest.foundation.llm.core.azure import AzureCompletionClient
from inquest.foundation.llm.core.factory import build_llm_client, build_llm_client_for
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


def _config(provider: str = "openai", **overrides: object) -> LlmConfig:
    """Default config for one provider. Tests set keys, never real credentials."""
    if provider == "azure":
        fields: dict[str, object] = {
            "llm_default_provider": provider,
            "llm_default_model": "test-model",
            "llm_default_api_key": "test-key",
            "llm_default_end_point": "https://test-resource.openai.azure.com",
            "llm_default_deployment": "test-deployment",
        }
    else:
        fields = {
            "llm_default_provider": provider,
            "llm_default_model": "test-model",
            f"llm_{provider}_messaging_api_key": "test-key",
        }
    fields.update(overrides)
    return LlmConfig(**fields)  # type: ignore[arg-type]


def _client(
    handler: object, *, provider: str = "openai"
) -> tuple[LlmCompletionPort, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[operator]

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handle))
    return build_llm_client(_config(provider), http), seen


def _ok(body: object) -> httpx.Response:
    return httpx.Response(200, json=body)


def test_factory_builds_all_configured_providers() -> None:
    """Every named provider builds a port holder with no I/O."""
    for provider in ("openai", "anthropic", "google", "muse", "azure"):
        assert isinstance(build_llm_client(_config(provider)), LlmCompletionPort)


def test_factory_refuses_without_key() -> None:
    """Empty key fails closed at build, before any request exists."""
    config = LlmConfig(llm_default_provider="openai", llm_default_model="m")
    with pytest.raises(NotConfiguredError):
        build_llm_client(config)


def test_complete_refuses_without_model() -> None:
    """Empty resolved model fails closed at call time."""
    resolved = ResolvedLlm(
        provider="openai",
        model="",
        endpoint="",
        api_key=SecretStr("k"),
        timeout_s=60.0,
        temperature=0.5,
        max_tokens=1024,
    )
    client = OpenAICompletionClient(resolved)
    with pytest.raises(NotConfiguredError):
        asyncio.run(client.complete(_request()))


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
        assert body["temperature"] == 0.5

    _run(scenario())


def test_openai_carries_tool_history_ids() -> None:
    """Assistant turns echo tool calls; tool turns carry the answered call id."""
    from inquest.foundation.llm.core.model import LlmToolCall

    async def scenario() -> None:
        client, seen = _client(
            lambda request: _ok(
                {
                    "choices": [
                        {
                            "message": {"content": "done"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 2},
                }
            )
        )
        request = CompletionRequest(
            messages=(
                ChatMessage(role=ChatRole.USER, content="rank these repos"),
                ChatMessage(
                    role=ChatRole.ASSISTANT,
                    content="calling owns.lookup",
                    tool_calls=(
                        LlmToolCall(
                            name="owns.lookup",
                            arguments='{"noun": "orders"}',
                            call_id="call_abc123",
                        ),
                    ),
                ),
                ChatMessage(
                    role=ChatRole.TOOL,
                    content='{"repos": []}',
                    call_id="call_abc123",
                ),
            )
        )
        result = await client.complete(request)
        assert result.text == "done"
        body = json.loads(seen[0].content.decode())
        assistant = body["messages"][1]
        assert assistant["tool_calls"] == [
            {
                "id": "call_abc123",
                "type": "function",
                "function": {"name": "owns.lookup", "arguments": '{"noun": "orders"}'},
            }
        ]
        tool = body["messages"][2]
        assert tool == {
            "role": "tool",
            "content": '{"repos": []}',
            "tool_call_id": "call_abc123",
        }

    _run(scenario())


def test_anthropic_maps_tool_history_to_blocks() -> None:
    """Assistant calls become tool_use blocks; tool turns merge into tool_result blocks."""
    from inquest.foundation.llm.core.anthropic import anthropic_messages
    from inquest.foundation.llm.core.model import LlmToolCall

    turns = anthropic_messages(
        (
            ChatMessage(role=ChatRole.USER, content="rank these repos"),
            ChatMessage(
                role=ChatRole.ASSISTANT,
                content="calling owns.lookup",
                tool_calls=(
                    LlmToolCall(
                        name="owns.lookup",
                        arguments='{"noun": "orders"}',
                        call_id="call_one",
                    ),
                    LlmToolCall(
                        name="repos.get",
                        arguments='{"repo_root": "shop/checkout"}',
                        call_id="call_two",
                    ),
                ),
            ),
            ChatMessage(role=ChatRole.TOOL, content='{"repos": []}', call_id="call_one"),
            ChatMessage(
                role=ChatRole.TOOL, content='{"repo_root": "shop/checkout"}', call_id="call_two"
            ),
        )
    )
    assert turns[0] == {"role": "user", "content": "rank these repos"}
    assistant = turns[1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "text", "text": "calling owns.lookup"}
    assert assistant["content"][1] == {
        "type": "tool_use",
        "id": "call_one",
        "name": "owns.lookup",
        "input": {"noun": "orders"},
    }
    assert turns[2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "call_one", "content": '{"repos": []}'},
            {
                "type": "tool_result",
                "tool_use_id": "call_two",
                "content": '{"repo_root": "shop/checkout"}',
            },
        ],
    }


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


def test_request_temperature_overrides_instance_default() -> None:
    """Explicit zero is honored; falsy does not fall back to the instance value."""

    async def scenario() -> None:
        client, seen = _client(lambda request: _ok({"choices": [{"message": {"content": "x"}}]}))
        request = CompletionRequest(
            messages=(ChatMessage(role=ChatRole.USER, content="hi"),), temperature=0.0
        )
        await client.complete(request)
        body = json.loads(seen[0].content.decode())
        assert body["temperature"] == 0.0

    _run(scenario())


def test_purpose_routing_selects_configured_provider() -> None:
    """The routing purpose resolves its own provider, model, and key."""
    config = LlmConfig(
        llm_default_provider="openai",
        llm_default_model="default-model",
        llm_openai_messaging_api_key="unused",
        llm_routing_provider="anthropic",
        llm_routing_model="routing-model",
        llm_anthropic_messaging_api_key="routing-key",
    )
    client = build_llm_client_for(config, "routing")
    assert isinstance(client, AnthropicCompletionClient)


def test_unknown_purpose_fails_closed() -> None:
    """Undeclared purposes refuse by name instead of guessing a provider."""
    with pytest.raises(NotConfiguredError):
        build_llm_client_for(_config(), "rerank")


def test_purpose_falls_back_to_defaults() -> None:
    """Unset purpose fields inherit the top-level defaults."""
    client = build_llm_client_for(_config("google"), "routing")
    assert isinstance(client, GoogleCompletionClient)


def test_purpose_without_model_fails_closed() -> None:
    """Empty model everywhere refuses with the purpose named."""
    config = LlmConfig(
        llm_default_provider="openai",
        llm_openai_messaging_api_key="k",
    )
    with pytest.raises(NotConfiguredError, match="routing"):
        build_llm_client_for(config, "routing")


def test_env_names_map_to_dotted_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dotted names read INQUEST_ upper-snake twins: dots become underscores."""
    monkeypatch.setenv("INQUEST_LLM_ROUTING_PROVIDER", "google")
    monkeypatch.setenv("INQUEST_LLM_ROUTING_MODEL", "env-model")
    monkeypatch.setenv("INQUEST_LLM_ROUTING_TEMPERATURE", "0.2")
    monkeypatch.setenv("INQUEST_LLM_GOOGLE_MESSAGING_API_KEY", "env-key")
    config = LlmConfig()
    assert config.llm_routing_provider == "google"
    assert config.llm_routing_model == "env-model"
    assert config.llm_routing_temperature == 0.2
    client = build_llm_client_for(config, "routing")
    assert isinstance(client, GoogleCompletionClient)


def test_azure_targets_deployment_url_with_api_key_header() -> None:
    """Azure posts to the deployment path with api-version query and api-key header."""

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
            ),
            provider="azure",
        )
        result = await client.complete(_request())
        assert result.text == "checkout timed out"
        assert result.provider == "azure"
        assert result.model == "test-model"
        request = seen[0]
        assert request.url.path == "/openai/deployments/test-deployment/chat/completions"
        assert request.url.params["api-version"] == "2024-02-01"
        assert request.headers["api-key"] == "test-key"
        assert "authorization" not in request.headers
        body = json.loads(request.content.decode())
        assert body["model"] == "test-deployment"
        assert body["messages"] == [{"role": "user", "content": "why did checkout fail?"}]

    _run(scenario())


def test_azure_refuses_each_missing_connection_piece() -> None:
    """Azure fails closed naming the missing endpoint, deployment, or key."""
    with pytest.raises(NotConfiguredError, match="endpoint"):
        build_llm_client(_config("azure", llm_default_end_point=""))
    with pytest.raises(NotConfiguredError, match="deployment"):
        build_llm_client(_config("azure", llm_default_deployment=""))
    with pytest.raises(NotConfiguredError, match="api key"):
        build_llm_client(_config("azure", llm_default_api_key=""))


def test_azure_env_names_map_to_default_level_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The operator's Azure keys land on the default-level connection fields."""
    monkeypatch.setenv("INQUEST_LLM_DEFAULT_PROVIDER", "azure")
    monkeypatch.setenv("INQUEST_LLM_DEFAULT_MODEL", "env-model")
    monkeypatch.setenv("INQUEST_LLM_DEFAULT_API_KEY", "env-key")
    monkeypatch.setenv("INQUEST_LLM_DEFAULT_END_POINT", "https://env-resource.openai.azure.com")
    monkeypatch.setenv("INQUEST_LLM_DEFAULT_DEPLOYMENT", "env-deployment")
    config = LlmConfig()
    assert config.llm_default_provider == "azure"
    assert config.llm_default_end_point == "https://env-resource.openai.azure.com"
    assert config.llm_default_deployment == "env-deployment"
    assert config.llm_default_api_version == "2024-02-01"
    client = build_llm_client(config)
    assert isinstance(client, AzureCompletionClient)


def test_azure_api_version_env_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pinned api-version wins over the driver default."""
    monkeypatch.setenv("INQUEST_LLM_DEFAULT_API_VERSION", "2025-01-01-preview")
    assert LlmConfig().llm_default_api_version == "2025-01-01-preview"
