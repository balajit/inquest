"""CXT-04 integration: a cached route map rejected for cause never reaches a tool result."""

from __future__ import annotations

import asyncio
import json

from inquest.registry.model import RepositoryDetails
from inquest.registry.route_map import RouteMap
from inquest.routing.cache import InMemoryRouteMapCache
from inquest.routing.model import RepoEntry
from inquest.routing.services import build_repo_guiding_agent
from tests.doubles.routing_ports import ScriptedRepoInventory


def _inventory() -> tuple[RepoEntry, ...]:
    return (
        RepoEntry(
            repo_root="shop/checkout",
            service_names=("checkout-handler",),
            datasource_ids=("checkout",),
            owns=("orders",),
        ),
    )


def _details(registry_digest: str) -> tuple[RepositoryDetails, ...]:
    return (
        RepositoryDetails(
            tenant_id="t",
            repo_root="shop/checkout",
            name="checkout",
            registry_digest=registry_digest,
            source_revision="sha-current",
        ),
    )


def test_stale_cached_route_map_never_reaches_a_graph_tool_result() -> None:
    """A route map built against an old registry is rejected, not silently used."""

    async def scenario() -> None:
        from inquest.foundation.llm.core.model import ChatRole, CompletionResult, LlmToolCall

        cache = InMemoryRouteMapCache()
        stale_map = RouteMap(tenant_id="t", registry_digest="old-registry-digest", digest="old-map")
        await cache.put("t", stale_map)

        class _SequencedLlm:
            def __init__(self, completions: list[CompletionResult]) -> None:
                self._queue = completions
                self.calls: list[object] = []

            async def complete(self, request: object) -> CompletionResult:
                self.calls.append(request)
                return self._queue[min(len(self.calls) - 1, len(self._queue) - 1)]

        llm = _SequencedLlm(
            [
                CompletionResult(
                    text="",
                    input_tokens=1,
                    output_tokens=1,
                    model="scripted",
                    provider="scripted",
                    stop_reason="stop",
                    tool_calls=(
                        LlmToolCall(name="services.list", arguments="{}", call_id="call-1"),
                    ),
                ),
                CompletionResult(
                    text="",
                    input_tokens=1,
                    output_tokens=1,
                    model="scripted",
                    provider="scripted",
                    stop_reason="stop",
                    tool_calls=(
                        LlmToolCall(
                            name="submit_repo_ranking",
                            arguments=(
                                '{"hints": [{"repo_root": "shop/checkout", '
                                '"reason": "owns orders"}]}'
                            ),
                            call_id="call-2",
                        ),
                    ),
                ),
            ]
        )
        agent = build_repo_guiding_agent(
            ScriptedRepoInventory(*_inventory()),
            llm=llm,  # type: ignore[arg-type]
            route_map_cache=cache,
            registry_details=_details(registry_digest="current-registry-digest"),
        )
        result = await agent.route(_request_for())
        assert [hint.repo_root for hint in result.hints] == ["shop/checkout"]

        # The services.list tool result, sent back as the first TOOL message,
        # must report the map as stale, never the stale map's own rows.
        tool_messages = [
            message
            for message in llm.calls[1].messages
            if message.role == ChatRole.TOOL  # type: ignore[attr-defined]
        ]
        assert tool_messages, "expected a tool-result message for services.list"
        payload = json.loads(tool_messages[0].content)
        assert payload["status"] == "stale_revision"
        assert payload["services"] == []
        # P1-04: a rejected map must never be reported as the digest in use.
        assert result.route_map_digest == ""

    asyncio.run(scenario())


def test_accepted_route_map_digest_propagates_to_routing_result() -> None:
    """P1-04 #5: a validated, accepted route map's digest reaches RoutingResult."""

    async def scenario() -> None:
        from inquest.foundation.llm.core.model import CompletionResult, LlmToolCall
        from inquest.routing.context_version import build_context_version

        current_details = _details(registry_digest="current-registry-digest")
        expected_registry_digest = build_context_version(
            "t", "inv-1", current_details
        ).registry_digest
        cache = InMemoryRouteMapCache()
        current_map = RouteMap(
            tenant_id="t", registry_digest=expected_registry_digest, digest="live-map-digest"
        )
        await cache.put("t", current_map)

        class _SequencedLlm:
            def __init__(self, completions: list[CompletionResult]) -> None:
                self._queue = completions
                self.calls: list[object] = []

            async def complete(self, request: object) -> CompletionResult:
                self.calls.append(request)
                return self._queue[min(len(self.calls) - 1, len(self._queue) - 1)]

        llm = _SequencedLlm(
            [
                CompletionResult(
                    text="",
                    input_tokens=1,
                    output_tokens=1,
                    model="scripted",
                    provider="scripted",
                    stop_reason="stop",
                    tool_calls=(
                        LlmToolCall(
                            name="submit_repo_ranking",
                            arguments=(
                                '{"hints": [{"repo_root": "shop/checkout", '
                                '"reason": "owns orders"}]}'
                            ),
                            call_id="call-1",
                        ),
                    ),
                ),
            ]
        )
        agent = build_repo_guiding_agent(
            ScriptedRepoInventory(*_inventory()),
            llm=llm,  # type: ignore[arg-type]
            route_map_cache=cache,
            registry_details=current_details,
        )
        result = await agent.route(_request_for())
        assert result.route_map_digest == "live-map-digest"

    asyncio.run(scenario())


def _request_for() -> object:
    from inquest.routing.model import RoutingRequest

    return RoutingRequest(tenant_id="t", frame_id="frm_abc", query="checkout fails")
