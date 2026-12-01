"""RepoGuidingAgent tests: ranking, goldens, replay, isolation, contract."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from inquest.code_intel.model import ColumnSchema, TableRef, TableSchema
from inquest.evidence.inventory import StaticRepoInventory
from inquest.routing.evidence import TableEvidenceRead
from inquest.routing.model import (
    DatasourceRouteSignals,
    LiveDataRead,
    RepoEntry,
    RepoGuidingAgentPort,
    RepoHint,
    RepoInventoryError,
    RoutingReference,
    RoutingRequest,
    ScopeHint,
)
from inquest.routing.rank import rank_services
from inquest.routing.services import build_repo_guiding_agent, inventory_digest
from inquest.runtime.db import DatabaseDialect, StoredCatalog
from tests.doubles import (
    ScriptedRepoGuidingAgent,
    ScriptedRepoInventory,
    assert_repo_guiding_port_contract,
    assert_repo_inventory_port_contract,
)


def _inventory() -> tuple[RepoEntry, ...]:
    return (
        RepoEntry(
            repo_root="shop/checkout",
            service_names=("checkout-handler",),
            datasource_ids=("checkout",),
            owns=("orders", "offer_id", "checkout_queue"),
            summary="takes payment for orders",
        ),
        RepoEntry(
            repo_root="shop/pricing",
            service_names=("pricing-engine", "premiums-engine"),
            datasource_ids=("pricing", "premiums"),
            owns=("offerpackage", "price_rule"),
            summary="sets prices and offers",
        ),
        RepoEntry(
            repo_root="shop/cart",
            service_names=("cart-handler",),
            datasource_ids=("cart",),
            owns=("cart", "cart_item"),
            summary="holds items before purchase",
        ),
    )


def _request(**overrides: object) -> RoutingRequest:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "frame_id": "frm_abc",
        "kind": "incident",
        "references": (RoutingReference(kind="table", value="orders:28000"),),
        "query": "checkout 500 on /orders",
    }
    fields.update(overrides)
    return RoutingRequest(**fields)  # type: ignore[arg-type]


def test_reference_hit_outranks_name_only() -> None:
    """Grounded table beats a name-only match, ranks deterministic."""
    result = rank_services(_request(), _inventory())
    assert [hint.repo_root for hint in result.hints] == ["shop/checkout"]
    assert result.hints[0].rank == 1
    assert "ref:orders" in result.hints[0].reason


def test_name_overlap_ranks_without_refs() -> None:
    """Query tokens alone route; investigation refs never match nouns."""
    request = _request(
        references=(RoutingReference(kind="investigation", value="i-abc123"),),
        query="pricing rule misfires",
    )
    result = rank_services(request, _inventory())
    assert [hint.repo_root for hint in result.hints] == ["shop/pricing"]
    assert result.hints[0].rank == 1
    assert "name:pricing" in result.hints[0].reason


def test_lookup_kind_boosts_grounded_services() -> None:
    """Lookup turns prefer ref-grounded entries; reason names the boost."""
    plain = rank_services(_request(), _inventory())
    lookup = rank_services(_request(kind="lookup"), _inventory())
    assert plain.hints[0].repo_root == lookup.hints[0].repo_root == "shop/checkout"
    assert "kind:lookup" in lookup.hints[0].reason
    assert "kind:lookup" not in plain.hints[0].reason


def test_ties_break_on_repo_root() -> None:
    """Equal scores order stably; ranks stay dense per position."""
    inventory = (
        RepoEntry(
            repo_root="shop/b-checkout",
            service_names=("checkout-handler",),
            datasource_ids=("b-checkout",),
            owns=("orders",),
        ),
        RepoEntry(
            repo_root="shop/a-checkout",
            service_names=("checkout-handler",),
            datasource_ids=("a-checkout",),
            owns=("orders",),
        ),
    )
    result = rank_services(_request(), inventory)
    assert [hint.repo_root for hint in result.hints] == [
        "shop/a-checkout",
        "shop/b-checkout",
    ]


def test_no_signal_returns_empty_hints() -> None:
    """Silence routes blind; empty is valid, never an error."""
    request = _request(references=(), query="unrelated weather")
    assert rank_services(request, _inventory()).hints == ()


def test_camel_split_matches_compound_service() -> None:
    """CamelCase PaymentOrchestrationHandler splits into payment plus orchestration."""
    inventory = (
        RepoEntry(
            repo_root="shop/pay",
            service_names=("PaymentOrchestrationHandler",),
            datasource_ids=("pay",),
            owns=(),
        ),
    )
    request = _request(references=(), query="payment orchestration circuit stays open")
    result = rank_services(request, inventory)
    assert [hint.repo_root for hint in result.hints] == ["shop/pay"]
    assert result.hints[0].reason == "name:orchestration,payment"


def test_plural_query_matches_singular_service() -> None:
    """Plural carts stems to cart; pinned to the name path with no refs."""
    request = _request(references=(), query="device selection carts")
    result = rank_services(request, _inventory())
    assert [hint.repo_root for hint in result.hints] == ["shop/cart"]
    assert result.hints[0].reason == "name:carts"


def test_corpus_stopword_alone_routes_blind() -> None:
    """Corpus-wide service is a stopword; service alone fires no hint."""
    request = _request(references=(), query="service status page")
    assert rank_services(request, _inventory()).hints == ()


def test_alias_alone_routes_blind() -> None:
    """Aliases are deprecated and ignored; alias-only overlap routes blind."""
    inventory = (
        RepoEntry(
            repo_root="shop/consent",
            service_names=("privacy-vault",),
            datasource_ids=("consent-store",),
            owns=(),
            aliases=("consent",),
        ),
    )
    request = _request(references=(), query="consent record missing")
    assert rank_services(request, inventory).hints == ()
    assert inventory_digest(inventory) == inventory_digest(
        (
            RepoEntry(
                repo_root="shop/consent",
                service_names=("privacy-vault",),
                datasource_ids=("consent-store",),
                owns=(),
            ),
        )
    )


def test_summary_signal_ranks_without_name_or_ref() -> None:
    """Curated repo summary grounds the route when names and refs miss."""
    inventory = (
        RepoEntry(
            repo_root="shop/fraud",
            service_names=("risk-engine",),
            datasource_ids=("fraud",),
            owns=(),
            summary="detects stolen cards",
        ),
    )
    request = _request(references=(), query="stolen cards spike overnight")
    result = rank_services(request, inventory)
    assert [hint.repo_root for hint in result.hints] == ["shop/fraud"]
    assert result.hints[0].reason == "desc:cards,stolen"


def test_empty_summary_abstains_from_summary_path() -> None:
    """Blank summaries never fire; names alone still route."""
    inventory = (
        RepoEntry(
            repo_root="shop/pay",
            service_names=("PaymentOrchestrationHandler",),
            datasource_ids=("pay",),
            owns=(),
        ),
    )
    request = _request(references=(), query="payment orchestration circuit stays open")
    result = rank_services(request, inventory)
    assert [hint.repo_root for hint in result.hints] == ["shop/pay"]
    assert "desc:" not in result.hints[0].reason


def test_replay_is_byte_equal() -> None:
    """Same frame plus same inventory replays identically."""
    first = rank_services(_request(), _inventory())
    assert rank_services(_request(), _inventory()) == first


def test_inventories_never_merge() -> None:
    """Identical service names under another tenant rank that inventory only."""
    other = (
        RepoEntry(
            repo_root="shop/checkout",
            service_names=("checkout-handler",),
            datasource_ids=("checkout",),
            owns=("ledger",),
        ),
    )
    result = rank_services(_request(tenant_id="other", query="unrelated weather"), other)
    assert result.hints == ()


def test_digest_changes_with_inventory() -> None:
    """Snapshot content hash moves on any entry change."""
    assert inventory_digest(_inventory()) != inventory_digest(_inventory()[:1])


def test_digest_moves_on_summary_change() -> None:
    """Curated summaries are snapshot content; edits move the digest."""
    edited = _inventory()[0].model_copy(update={"summary": "changed till summary"})
    assert inventory_digest(_inventory()) != inventory_digest((edited, *_inventory()[1:]))


def test_service_ranks_and_logs() -> None:
    """Built agent routes through its inventory port; the port holds structurally."""

    async def scenario() -> None:
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()))
        assert isinstance(agent, RepoGuidingAgentPort)
        result = await agent.route(_request())
        assert result.hints[0].repo_root == "shop/checkout"
        resolved = await agent.resolve_scope("t", result.hints)
        assert [hint.datasource_id for hint in resolved] == ["checkout"]
        assert resolved[0].rank == 1

    asyncio.run(scenario())


def test_contract_holds_for_scripted() -> None:
    """Shared routing shape passes for the scripted fake."""
    assert_repo_guiding_port_contract(ScriptedRepoGuidingAgent)


def test_contract_holds_for_ranker() -> None:
    """Shared routing shape passes for the deterministic ranker."""
    assert_repo_guiding_port_contract(lambda: build_repo_guiding_agent(ScriptedRepoInventory()))


def test_inventory_contract_holds_for_scripted() -> None:
    """Shared inventory shape passes for the scripted fake."""
    assert_repo_inventory_port_contract(ScriptedRepoInventory)


def test_static_inventory_round_trips_add_remove() -> None:
    """File store lists, upserts, removes; unknown removal refuses."""
    import json
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        from pathlib import Path

        path = Path(tmp) / "corpus.json"
        path.write_text(
            json.dumps({"name": "t", "revision": "bench-1", "repos": []}),
            encoding="utf-8",
        )
        store = StaticRepoInventory(path, "t")

        async def scenario() -> None:
            assert await store.list_repos("t") == ()
            entry = _inventory()[0]
            await store.add_or_update("t", entry)
            await store.add_or_update("t", entry)
            assert await store.list_repos("t") == (entry,)
            with pytest.raises(RepoInventoryError):
                await store.list_repos("other")
            await store.remove("t", "shop/checkout")
            assert await store.list_repos("t") == ()
            with pytest.raises(RepoInventoryError):
                await store.remove("t", "shop/checkout")

        asyncio.run(scenario())
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["revision"] == "bench-1"
        assert raw["repos"] == []


def _llm_agent(*entries: RepoEntry, text: str):
    """RepoGuidingAgent wired to a scripted LLM answering canned JSON."""
    from tests.doubles import ScriptedLlmCompletion

    return build_repo_guiding_agent(
        ScriptedRepoInventory(*entries), llm=ScriptedLlmCompletion(text)
    )


def test_prompt_renders_system_and_user() -> None:
    """Prompt carries the rubric, the frame, and every inventory row verbatim."""
    from inquest.routing.prompt import render_routing_prompt, routing_tools

    system, user = render_routing_prompt(_request(), _inventory())
    assert system.role.value == "system"
    assert "submit_repo_ranking" in system.content
    assert "WORKFLOW" in system.content
    assert "OWNS" in system.content
    assert "repo_roots" in system.content
    assert "datasource_id" not in system.content
    assert "datasource_ids=" not in user.content
    assert "acme-shop" not in system.content
    tools = routing_tools()
    assert "submit_repo_ranking" in [tool.name for tool in tools]
    assert "read-only graph tools" in system.content
    assert user.role.value == "user"
    assert "shop/checkout" in user.content
    assert "checkout" in user.content
    assert "orders:28000" in user.content
    assert "takes payment for orders" in user.content
    assert "datasource_ids=" not in user.content
    assert "aliases=" not in user.content
    assert "ALIAS" not in system.content
    second = render_routing_prompt(_request(), _inventory())
    assert (system, user) == second


def _live_snapshot(*, tables: tuple[object, ...] = ()) -> StoredCatalog:
    return StoredCatalog(
        tenant_id="t",
        datasource_id="checkout",
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint="fp",
        tables=tables,  # type: ignore[arg-type]
        counts={},
        outcomes={},
        trend_outcomes={},
        reflected_at=datetime.now(UTC) - timedelta(seconds=42),
        checked_at=datetime.now(UTC),
    )


class _FaultySnapshot:
    async def aget(self, tenant_id: str, datasource_id: str) -> None:
        raise RuntimeError("snapshot unavailable")


class _FaultyEvidence:
    async def evidence_for(self, tenant_id: str, datasource_id: str) -> TableEvidenceRead:
        raise RuntimeError("evidence unavailable")


class _EmptyEvidence:
    async def evidence_for(self, tenant_id: str, datasource_id: str) -> TableEvidenceRead:
        return TableEvidenceRead(
            rows={},
            snapshot=LiveDataRead(status="available_empty", provenance="snapshot"),
            ledger=LiveDataRead(status="available_empty", provenance="ledger"),
        )


async def _live_status(agent: object) -> dict[str, LiveDataRead]:
    return (await agent._live_tool_data("t", _inventory()))[3]  # type: ignore[attr-defined]


def test_live_data_status_preserves_source_combinations() -> None:
    """Independent reads distinguish empty, unavailable, and stale fallback."""

    async def scenario() -> None:
        from tests.doubles.catalog_ports import PresetSnapshots

        empty = _live_snapshot()
        populated = _live_snapshot(
            tables=(
                TableSchema(
                    table_ref=TableRef(datasource_id="checkout", table_name="orders"),
                    columns=(ColumnSchema(name="id", data_type="TEXT"),),
                ),
            )
        )
        cases = (
            (
                "snapshot unavailable + evidence empty",
                _FaultySnapshot(),
                _EmptyEvidence(),
                "unavailable",
                "available_empty",
                "unavailable",
            ),
            (
                "snapshot empty + evidence unavailable",
                PresetSnapshots(empty),
                _FaultyEvidence(),
                "available_empty",
                "unavailable",
                "unavailable",
            ),
            (
                "snapshot data + evidence unavailable",
                PresetSnapshots(populated),
                _FaultyEvidence(),
                "available_with_data",
                "unavailable",
                "fallback-stale",
            ),
            (
                "both unavailable",
                _FaultySnapshot(),
                _FaultyEvidence(),
                "unavailable",
                "unavailable",
                "unavailable",
            ),
            (
                "both healthy and empty",
                PresetSnapshots(empty),
                _EmptyEvidence(),
                "available_empty",
                "available_empty",
                "available_empty",
            ),
        )
        for _, snapshots, evidence, snapshot_status, evidence_status, aggregate in cases:
            agent = build_repo_guiding_agent(
                ScriptedRepoInventory(*_inventory()), snapshots=snapshots, evidence=evidence
            )
            status = await _live_status(agent)
            assert status["checkout:snapshot"].status == snapshot_status
            assert status["checkout:evidence"].status == evidence_status
            assert status["checkout"].status == aggregate
            if aggregate == "fallback-stale":
                assert status["checkout"].provenance == "snapshot-fallback"
                assert status["checkout"].age_seconds is not None

    asyncio.run(scenario())


def test_live_data_status_renders_prompt_and_tool_fallback_provenance() -> None:
    """Stale snapshot substitution is explicit in both model-facing paths."""

    async def scenario() -> None:
        from inquest.routing.prompt import render_routing_prompt
        from inquest.routing.tools import run_graph_tool
        from tests.doubles.catalog_ports import PresetSnapshots

        snapshot = _live_snapshot(
            tables=(
                TableSchema(
                    table_ref=TableRef(datasource_id="checkout", table_name="orders"),
                    columns=(ColumnSchema(name="id", data_type="TEXT"),),
                ),
            )
        )
        agent = build_repo_guiding_agent(
            ScriptedRepoInventory(*_inventory()),
            snapshots=PresetSnapshots(snapshot),
            evidence=_FaultyEvidence(),
        )
        statuses = await _live_status(agent)
        system, _ = render_routing_prompt(_request(), _inventory(), availability=statuses)
        assert "checkout=fallback-stale" in system.content
        assert "provenance=snapshot-fallback" in system.content
        assert "age_s=42" in system.content
        result = run_graph_tool(
            "tables.hot",
            '{"datasource_id":"checkout"}',
            _inventory(),
            None,
            activity={"checkout": {}},
            availability=statuses,
        )
        assert '"status": "fallback-stale"' in result
        assert '"provenance": "snapshot-fallback"' in result

    asyncio.run(scenario())


def test_agent_uses_llm_hints_verbatim() -> None:
    """Wired LLM decides: valid roots keep model order, strategy reports llm."""

    async def scenario() -> None:
        agent = _llm_agent(
            *_inventory(),
            text='[{"repo_root": "shop/cart", "reason": "owns cart"},'
            ' {"repo_root": "shop/checkout", "reason": "fallback"}]',
        )
        result = await agent.route(_request())
        assert [(h.repo_root, h.rank) for h in result.hints] == [
            ("shop/cart", 1),
            ("shop/checkout", 2),
        ]
        assert result.strategy == "llm"

    asyncio.run(scenario())


def test_agent_rejects_unknown_roots_when_output_exceeds_cap() -> None:
    """Oversized output is rejected rather than silently truncated."""

    async def scenario() -> None:
        agent = _llm_agent(
            *_inventory(),
            text="["
            '{"repo_root": "ghost/repo", "reason": "hallucinated"},'
            '{"repo_root": "shop/pricing", "reason": "owns price"},'
            '{"repo_root": "shop/cart", "reason": "owns cart"},'
            '{"repo_root": "shop/checkout", "reason": "extra"}'
            "]",
        )
        result = await agent.route(_request())
        assert result.hints == ()
        assert result.outcome == "unparseable"
        assert result.strategy == "llm"

    asyncio.run(scenario())


def test_agent_malformed_llm_falls_back_to_blind() -> None:
    """Unparseable model output degrades to empty hints, never raises."""

    async def scenario() -> None:
        agent = _llm_agent(*_inventory(), text="not json at all")
        result = await agent.route(_request())
        assert result.hints == ()
        assert result.strategy == "llm"
        assert result.outcome == "unparseable"

    asyncio.run(scenario())


@pytest.mark.parametrize("reason", [None, "", 42])
def test_agent_rejects_invalid_reason(reason: object) -> None:
    """Malformed reason fields fail closed without leaking validation errors."""

    async def scenario() -> None:
        import json

        agent = _llm_agent(
            *_inventory(),
            text=json.dumps([{"repo_root": "shop/cart", "reason": reason}]),
        )
        result = await agent.route(_request())
        assert result.hints == ()
        assert result.outcome == "unparseable"

    asyncio.run(scenario())


def test_agent_rejects_duplicate_roots_and_unknown_only() -> None:
    """Duplicate and all-unknown answers are not valid empty rankings."""

    async def scenario() -> None:
        duplicate = _llm_agent(
            *_inventory(),
            text='[{"repo_root":"shop/cart","reason":"one"},'
            '{"repo_root":"shop/cart","reason":"two"}]',
        )
        unknown = _llm_agent(*_inventory(), text='[{"repo_root":"ghost/repo","reason":"unknown"}]')
        assert (await duplicate.route(_request())).outcome == "unparseable"
        assert (await unknown.route(_request())).outcome == "unparseable"

    asyncio.run(scenario())


def test_agent_prefers_tool_call_over_text() -> None:
    """Tool call wins; text is ignored when a valid call exists."""

    async def scenario() -> None:
        from inquest.foundation.llm.core.model import LlmToolCall
        from tests.doubles import ScriptedLlmCompletion

        llm = ScriptedLlmCompletion(
            text="not json at all",
            tool_calls=(
                LlmToolCall(
                    name="submit_repo_ranking",
                    arguments='{"hints": [{"repo_root": "shop/cart", "reason": "owns cart"}]}',
                ),
            ),
        )
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()), llm=llm)
        result = await agent.route(_request())
        assert [(h.repo_root, h.rank) for h in result.hints] == [("shop/cart", 1)]
        assert result.strategy == "llm"
        assert "submit_repo_ranking" in [tool.name for tool in llm.calls[0].tools]
        assert llm.calls[0].tool_choice == "required"

    asyncio.run(scenario())


def test_exposed_path_routes_functionality() -> None:
    """Served routes ground the query; a name-only rival loses."""
    inventory = (
        RepoEntry(
            repo_root="shop/orders-api",
            service_names=("orders-service",),
            datasource_ids=("orders-api",),
            owns=(),
            exposed_paths=("/v1/orders", "/v1/orders/{id}"),
            summary="serves order records",
        ),
        RepoEntry(
            repo_root="shop/notify",
            service_names=("orders-notifier",),
            datasource_ids=("notify",),
            owns=(),
            summary="sends notifications",
        ),
    )
    request = _request(references=(), query="checkout 500 on /orders")
    result = rank_services(request, inventory)
    assert [hint.repo_root for hint in result.hints] == ["shop/orders-api"]
    assert "path:orders" in result.hints[0].reason


def test_path_template_placeholders_do_not_ground() -> None:
    """Placeholder segments never fire; the concrete segment does."""
    inventory = (
        RepoEntry(
            repo_root="shop/orders-api",
            service_names=("orders-service",),
            datasource_ids=("orders-api",),
            owns=(),
            exposed_paths=("/v1/orders/{id}",),
            summary="serves order records",
        ),
    )
    assert rank_services(_request(references=(), query="lookup id"), inventory).hints == ()
    result = rank_services(_request(references=(), query="orders by id"), inventory)
    assert [hint.repo_root for hint in result.hints] == ["shop/orders-api"]


def test_path_reference_grounds_exposed_route() -> None:
    """Path-kind refs rank the serving repo like an owns ref."""
    inventory = (
        RepoEntry(
            repo_root="shop/orders-api",
            service_names=("orders-service",),
            datasource_ids=("orders-api",),
            owns=(),
            exposed_paths=("/v1/orders",),
            summary="serves order records",
        ),
        RepoEntry(
            repo_root="shop/cart",
            service_names=("cart-handler",),
            datasource_ids=("cart",),
            owns=("cart",),
            summary="holds items before purchase",
        ),
    )
    request = _request(
        references=(RoutingReference(kind="path", value="/v1/orders"),),
        query="checkout 500",
    )
    result = rank_services(request, inventory)
    assert result.hints[0].repo_root == "shop/orders-api"
    assert "ref:/v1/orders" in result.hints[0].reason


def test_digest_moves_on_exposed_path_change() -> None:
    """Served-route edits are snapshot content; alias edits still never move it."""
    edited = _inventory()[0].model_copy(update={"exposed_paths": ("/v1/orders",)})
    assert inventory_digest(_inventory()) != inventory_digest((edited, *_inventory()[1:]))


def test_prompt_renders_bounded_paths() -> None:
    """Inventory lines carry the served surface, truncated, for judge parity."""
    from inquest.routing.prompt import render_routing_prompt

    entries = (
        RepoEntry(
            repo_root="shop/orders-api",
            service_names=("orders-service",),
            datasource_ids=("orders-api",),
            owns=("orders",),
            exposed_paths=tuple(f"/v1/orders/{index}" for index in range(10)),
            summary="serves order records",
        ),
    )
    _, user = render_routing_prompt(_request(), entries)
    assert "paths=/v1/orders/0" in user.content
    assert "..." in user.content
    assert "aliases=" not in user.content


def test_python_servers_flow_into_route_map_and_ranker() -> None:
    """FastAPI serving surface reaches the ranker through the route map."""
    from inquest.code_intel.python.boundary import extract_python_boundary
    from inquest.registry.route_map import build_route_map

    boundary = extract_python_boundary(
        "shop/api.py",
        "from fastapi import FastAPI\napp = FastAPI()\n"
        '@app.get("/shop/browse")\ndef browse():\n    return {}\n',
    )
    route_map = build_route_map(
        boundary.servers, (), tenant_id="t", repo_roots={"shop/browse": "shop"}
    )
    (node,) = route_map.nodes
    assert "/shop/browse" in node.exposed_paths
    entry = RepoEntry(
        repo_root=node.repo,
        service_names=("browse-service",),
        datasource_ids=("browse",),
        owns=(),
        exposed_paths=node.exposed_paths,
        summary="serves browse results",
    )
    result = rank_services(_request(references=(), query="browse page fails"), (entry,))
    assert [hint.repo_root for hint in result.hints] == [node.repo]
    assert "path:browse" in result.hints[0].reason


def test_agent_without_llm_stays_deterministic() -> None:
    """No LLM wired means the ranker decides and says so."""

    async def scenario() -> None:
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()))
        result = await agent.route(_request())
        assert result.hints[0].repo_root == "shop/checkout"
        assert result.strategy == "deterministic"

    asyncio.run(scenario())


def test_prompt_budget_per_repo_and_total() -> None:
    """Each repo line stays within 100 tokens; the whole prompt stays under 100*(n+2)."""
    from inquest.routing.prompt import estimate_tokens, render_repo_line, render_routing_prompt

    inventory = (
        RepoEntry(
            repo_root="shop/big",
            service_names=("big-service",),
            datasource_ids=("big",),
            owns=tuple(f"table_{index}" for index in range(30)),
            exposed_paths=tuple(f"/v1/resource/{index}" for index in range(40)),
            summary="does big things across the estate with many tables",
            responsibilities="owns operational health " * 20,
            workflows="handles checkout flow " * 20,
        ),
        *_inventory(),
    )
    for entry in inventory:
        assert estimate_tokens(render_repo_line(entry)) <= 100
        assert "aliases=" not in render_repo_line(entry)
    system, user = render_routing_prompt(_request(), inventory)
    total = estimate_tokens(system.content) + estimate_tokens(user.content)
    assert total < 100 * (len(inventory) + 2)


def test_prompt_truncation_prefers_workflows_first() -> None:
    """Over-budget lines shrink workflows before responsibilities, then paths."""
    from inquest.routing.prompt import render_repo_line

    full = RepoEntry(
        repo_root="shop/big",
        service_names=("big-service",),
        datasource_ids=("big",),
        owns=("orders",),
        summary="handles orders",
        responsibilities="r " * 200,
        workflows="w " * 200,
    )
    line = render_repo_line(full)
    assert "responsibilities=" in line
    assert len(line) <= 396
    lean = full.model_copy(update={"workflows": ""})
    assert len(render_repo_line(lean)) <= 396


class _SequencedLlm:
    """Replay canned completions in order. Records requests, no I/O."""

    def __init__(self, completions: list[object]) -> None:
        from inquest.foundation.llm.core.model import CompletionResult

        self._queue = [item if isinstance(item, CompletionResult) else item for item in completions]
        self.calls: list[object] = []

    async def complete(self, request: object) -> object:
        """Return the next canned completion."""
        self.calls.append(request)
        return self._queue[min(len(self.calls) - 1, len(self._queue) - 1)]


def _completion(
    text: str = "",
    tool_calls: tuple[object, ...] = (),
    model: str = "scripted",
) -> object:
    from inquest.foundation.llm.core.model import CompletionResult

    return CompletionResult(
        text=text,
        input_tokens=1,
        output_tokens=1,
        model=model,
        provider="scripted",
        stop_reason="stop",
        tool_calls=tool_calls,  # type: ignore[arg-type]
    )


def _call(name: str, arguments: str, call_id: str = "") -> object:
    from inquest.foundation.llm.core.model import LlmToolCall

    return LlmToolCall(name=name, arguments=arguments, call_id=call_id)


def test_agent_runs_graph_tool_then_submits() -> None:
    """One graph read feeds the terminal submit; tool results ride TOOL messages."""

    async def scenario() -> None:
        from inquest.foundation.llm.core.model import ChatRole

        llm = _SequencedLlm(
            [
                _completion(
                    tool_calls=(_call("owns.lookup", '{"noun": "orders"}', "call history"),),
                ),
                _completion(
                    tool_calls=(
                        _call(
                            "submit_repo_ranking",
                            '{"hints": [{"repo_root": "shop/checkout", "reason": "owns orders"}]}',
                        ),
                    )
                ),
            ]
        )
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()), llm=llm)  # type: ignore[arg-type]
        result = await agent.route(_request())
        assert [hint.repo_root for hint in result.hints] == ["shop/checkout"]
        assert result.strategy == "llm"
        assert len(llm.calls) == 2
        second = llm.calls[1]  # type: ignore[union-attr]
        roles = [message.role for message in second.messages]  # type: ignore[union-attr]
        assert ChatRole.TOOL in roles
        assert "shop/checkout" in second.messages[-1].content  # type: ignore[union-attr]
        history = second.messages  # type: ignore[union-attr]
        assert history[-2].tool_calls[0].call_id == "call history"
        assert history[-1].call_id == "call history"

    asyncio.run(scenario())


def test_agent_answers_every_parallel_call() -> None:
    """One turn with several graph calls gets one tool result per call id."""

    async def scenario() -> None:
        llm = _SequencedLlm(
            [
                _completion(
                    tool_calls=(
                        _call("repos.get", '{"repo_root": "shop/checkout"}', "call_one"),
                        _call("repos.get", '{"repo_root": "shop/cart"}', "call_two"),
                    ),
                ),
                _completion(
                    tool_calls=(
                        _call(
                            "submit_repo_ranking",
                            '{"hints": [{"repo_root": "shop/checkout", "reason": "ok"}]}',
                        ),
                    )
                ),
            ]
        )
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()), llm=llm)  # type: ignore[arg-type]
        result = await agent.route(_request())
        assert [hint.repo_root for hint in result.hints] == ["shop/checkout"]
        second = llm.calls[1]  # type: ignore[union-attr]
        tools = [m for m in second.messages if m.role.value == "tool"]  # type: ignore[union-attr]
        assert [m.call_id for m in tools] == ["call_one", "call_two"]

    asyncio.run(scenario())


def test_agent_budget_expiry_returns_empty() -> None:
    """Five graph turns without submit degrade to empty hints, never a guess."""

    async def scenario() -> None:
        llm = _SequencedLlm(
            [
                _completion(
                    tool_calls=(_call("repos.list", "{}"),),
                )
            ]
        )
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()), llm=llm)  # type: ignore[arg-type]
        result = await agent.route(_request())
        assert result.hints == ()
        assert result.strategy == "llm"
        assert len(llm.calls) == 5

    asyncio.run(scenario())


def test_agent_repeated_call_stops_graph_reads() -> None:
    """A repeated call with identical args narrows the next turn to submit only."""

    async def scenario() -> None:
        llm = _SequencedLlm(
            [
                _completion(tool_calls=(_call("repos.list", "{}"),)),
                _completion(tool_calls=(_call("repos.list", "{}"),)),
                _completion(
                    tool_calls=(
                        _call(
                            "submit_repo_ranking",
                            '{"hints": [{"repo_root": "shop/cart", "reason": "ok"}]}',
                        ),
                    )
                ),
            ]
        )
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()), llm=llm)  # type: ignore[arg-type]
        result = await agent.route(_request())
        assert [hint.repo_root for hint in result.hints] == ["shop/cart"]
        third = llm.calls[2]  # type: ignore[union-attr]
        assert [tool.name for tool in third.tools] == ["submit_repo_ranking"]  # type: ignore[union-attr]

    asyncio.run(scenario())


def test_agent_google_provider_fails_closed() -> None:
    """Google plus tools never reaches the model; empty hints, no call."""

    async def scenario() -> None:
        from tests.doubles import ScriptedLlmCompletion

        llm = ScriptedLlmCompletion(text="[]")
        agent = build_repo_guiding_agent(
            ScriptedRepoInventory(*_inventory()), llm=llm, provider="google"
        )
        result = await agent.route(_request())
        assert result.hints == ()
        assert result.strategy == "llm"
        assert llm.calls == []

    asyncio.run(scenario())


def test_graph_tools_bound_and_error_on_unknown() -> None:
    """Graph reads stay bounded; unknown roots return a tool error payload."""
    import json

    from inquest.routing.tools import graph_tool_names, routing_tools, run_graph_tool

    assert "submit_repo_ranking" in [tool.name for tool in routing_tools()]
    assert "repos.list" in graph_tool_names()
    payload = run_graph_tool("repos.get", '{"repo_root": "nope"}', _inventory(), None)
    assert "unknown repo_root" in payload
    payload = run_graph_tool("owns.lookup", '{"noun": "orders"}', _inventory(), None)
    assert "shop/checkout" in payload
    rows = json.loads(run_graph_tool("tables.hubs", "{}", _inventory(), None))["hubs"]
    assert len(rows) <= 20


def test_route_map_cache_round_trip_and_expiry() -> None:
    """Cache hits carry node counts; expiry misses without a backend."""

    async def scenario() -> None:
        import asyncio as _asyncio

        from inquest.registry.route_map import RouteMap
        from inquest.routing.cache import InMemoryRouteMapCache

        cache = InMemoryRouteMapCache()
        assert await cache.get("t") is None
        await cache.put("t", RouteMap(tenant_id="t", nodes=(), edges=()), ttl_s=0.01)
        assert await cache.get("t") is not None
        await _asyncio.sleep(0.02)
        assert await cache.get("t") is None

    asyncio.run(scenario())


def _hints() -> tuple[RepoHint, ...]:
    return (
        RepoHint(repo_root="shop/checkout", rank=1, reason="ref:orders"),
        RepoHint(repo_root="shop/pricing", rank=2, reason="ref:price"),
        RepoHint(repo_root="shop/cart", rank=3, reason="ref:cart"),
    )


def _resolve(**signals: dict[str, object]) -> tuple[ScopeHint, ...]:
    agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()))
    parsed = {
        name: DatasourceRouteSignals(**spec)  # type: ignore[arg-type]
        for name, spec in signals.items()
    }
    resolved = asyncio.run(agent.resolve_scope("t", _hints(), parsed))
    assert all(isinstance(hint, ScopeHint) for hint in resolved)
    return resolved


def test_resolve_scope_follows_repo_rank_without_signals() -> None:
    """No signals means today's order: repo rank, then sorted datasource."""
    assert [hint.datasource_id for hint in _resolve()] == [
        "checkout",
        "premiums",
        "pricing",
        "cart",
    ]
    assert all("verified" not in hint.reason and "hot" not in hint.reason for hint in _resolve())


def test_resolve_scope_verified_owns_the_order() -> None:
    """A verified datasource leads even from the last-ranked repo; nothing drops."""
    resolved = _resolve(cart={"verified": True})
    assert [hint.datasource_id for hint in resolved][0] == "cart"
    assert {hint.datasource_id for hint in resolved} == {
        "checkout",
        "premiums",
        "pricing",
        "cart",
    }
    assert "verified" in resolved[0].reason
    # Rank describes the emitted consult order, which the gateway follows.
    assert [hint.rank for hint in resolved] == [1, 2, 3, 4]


def test_resolve_scope_hot_breaks_ties() -> None:
    """Hotness reorders within a verification class without touching repo rank."""
    resolved = _resolve(pricing={"hot": True})
    ids = [hint.datasource_id for hint in resolved]
    assert ids.index("pricing") < ids.index("premiums")
    assert "hot" in next(hint.reason for hint in resolved if hint.datasource_id == "pricing")
    # Cold datasources keep their repo-ranked positions around the hot one.
    assert ids[0] == "checkout"


def test_resolve_scope_verified_repo_rank_hot() -> None:
    """Ordering keys compose: verified class, then repo rank, then hot."""
    resolved = _resolve(
        premiums={"verified": True, "hot": True},
        cart={"verified": True},
        pricing={"hot": True},
    )
    assert [hint.datasource_id for hint in resolved] == [
        "premiums",
        "cart",
        "checkout",
        "pricing",
    ]
