"""RepoGuidingAgent tests: ranking, goldens, replay, isolation, contract."""

from __future__ import annotations

import asyncio

import pytest

from inquest.evidence.inventory import StaticRepoInventory
from inquest.routing.model import (
    RepoEntry,
    RepoGuidingAgentPort,
    RepoInventoryError,
    RoutingReference,
    RoutingRequest,
)
from inquest.routing.rank import rank_services
from inquest.routing.services import build_repo_guiding_agent, inventory_digest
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
            service_names=("checkout-service",),
            datasource_ids=("checkout",),
            owns=("orders", "offer_id", "checkout_queue"),
        ),
        RepoEntry(
            repo_root="shop/pricing",
            service_names=("pricing-service", "shoppremiums-service"),
            datasource_ids=("pricing", "premiums"),
            owns=("offerpackage", "price_rule"),
        ),
        RepoEntry(
            repo_root="shop/cart",
            service_names=("cart-service",),
            datasource_ids=("cart",),
            owns=("cart", "cart_item"),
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
    assert [hint.datasource_id for hint in result.hints] == ["checkout"]
    assert result.hints[0].rank == 1
    assert "ref:orders" in result.hints[0].reason


def test_name_overlap_ranks_without_refs() -> None:
    """Query tokens alone route; investigation refs never match nouns."""
    request = _request(
        references=(RoutingReference(kind="investigation", value="i-abc123"),),
        query="pricing rule misfires",
    )
    result = rank_services(request, _inventory())
    assert [hint.datasource_id for hint in result.hints] == ["premiums", "pricing"]
    assert all(hint.rank == 1 for hint in result.hints)
    assert all("name:pricing" in hint.reason for hint in result.hints)


def test_lookup_kind_boosts_grounded_services() -> None:
    """Lookup turns prefer ref-grounded entries; reason names the boost."""
    plain = rank_services(_request(), _inventory())
    lookup = rank_services(_request(kind="lookup"), _inventory())
    assert plain.hints[0].datasource_id == lookup.hints[0].datasource_id == "checkout"
    assert "kind:lookup" in lookup.hints[0].reason
    assert "kind:lookup" not in plain.hints[0].reason


def test_ties_break_on_repo_root() -> None:
    """Equal scores order stably; ranks stay dense per position."""
    inventory = (
        RepoEntry(
            repo_root="shop/b-checkout",
            service_names=("checkout-service",),
            datasource_ids=("b-checkout",),
            owns=("orders",),
        ),
        RepoEntry(
            repo_root="shop/a-checkout",
            service_names=("checkout-service",),
            datasource_ids=("a-checkout",),
            owns=("orders",),
        ),
    )
    result = rank_services(_request(), inventory)
    assert [hint.datasource_id for hint in result.hints] == ["a-checkout", "b-checkout"]


def test_no_signal_returns_empty_hints() -> None:
    """Silence routes blind; empty is valid, never an error."""
    request = _request(references=(), query="unrelated weather")
    assert rank_services(request, _inventory()).hints == ()


def test_camel_split_matches_compound_service() -> None:
    """CamelCase PaymentOrchestrationService splits into payment plus orchestration."""
    inventory = (
        RepoEntry(
            repo_root="shop/pay",
            service_names=("PaymentOrchestrationService",),
            datasource_ids=("pay",),
            owns=(),
        ),
    )
    request = _request(references=(), query="payment orchestration circuit stays open")
    result = rank_services(request, inventory)
    assert [hint.datasource_id for hint in result.hints] == ["pay"]
    assert result.hints[0].reason == "name:orchestration,payment"


def test_plural_query_matches_singular_service() -> None:
    """Plural carts stems to cart; pinned to the name path with no refs."""
    request = _request(references=(), query="device selection carts")
    result = rank_services(request, _inventory())
    assert [hint.datasource_id for hint in result.hints] == ["cart"]
    assert result.hints[0].reason == "name:carts"


def test_corpus_stopword_alone_routes_blind() -> None:
    """Corpus-wide service is a stopword; service alone fires no hint."""
    request = _request(references=(), query="service status page")
    assert rank_services(request, _inventory()).hints == ()


def test_alias_match_routes_without_name_overlap() -> None:
    """Curated alias consent fires with no service-name overlap possible."""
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
    result = rank_services(request, inventory)
    assert [hint.datasource_id for hint in result.hints] == ["consent-store"]
    assert result.hints[0].reason == "name:consent"


def test_replay_is_byte_equal() -> None:
    """Same frame plus same inventory replays identically."""
    first = rank_services(_request(), _inventory())
    assert rank_services(_request(), _inventory()) == first


def test_inventories_never_merge() -> None:
    """Identical service names under another tenant rank that inventory only."""
    other = (
        RepoEntry(
            repo_root="shop/checkout",
            service_names=("checkout-service",),
            datasource_ids=("checkout",),
            owns=("ledger",),
        ),
    )
    result = rank_services(_request(tenant_id="other", query="unrelated weather"), other)
    assert result.hints == ()


def test_digest_changes_with_inventory() -> None:
    """Snapshot content hash moves on any entry change."""
    assert inventory_digest(_inventory()) != inventory_digest(_inventory()[:1])


def test_service_ranks_and_logs() -> None:
    """Built agent routes through its inventory port; the port holds structurally."""

    async def scenario() -> None:
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()))
        assert isinstance(agent, RepoGuidingAgentPort)
        result = await agent.route(_request())
        assert result.hints[0].datasource_id == "checkout"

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
        store = StaticRepoInventory(path)

        async def scenario() -> None:
            assert await store.list_repos("t") == ()
            entry = _inventory()[0]
            await store.add_or_update(entry)
            await store.add_or_update(entry)
            assert await store.list_repos("t") == (entry,)
            await store.remove("shop/checkout")
            assert await store.list_repos("t") == ()
            with pytest.raises(RepoInventoryError):
                await store.remove("shop/checkout")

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
    from inquest.routing.prompt import render_routing_prompt

    system, user = render_routing_prompt(_request(), _inventory())
    assert system.role.value == "system"
    assert "JSON array" in system.content
    assert user.role.value == "user"
    assert "shop/checkout" in user.content
    assert "checkout" in user.content
    assert "orders:28000" in user.content
    second = render_routing_prompt(_request(), _inventory())
    assert (system, user) == second


def test_agent_uses_llm_hints_verbatim() -> None:
    """Wired LLM decides: valid ids keep model order, strategy reports llm."""

    async def scenario() -> None:
        agent = _llm_agent(
            *_inventory(),
            text='[{"datasource_id": "cart", "reason": "owns cart"},'
            ' {"datasource_id": "checkout", "reason": "fallback"}]',
        )
        result = await agent.route(_request())
        assert [(h.datasource_id, h.rank) for h in result.hints] == [
            ("cart", 1),
            ("checkout", 2),
        ]
        assert result.strategy == "llm"

    asyncio.run(scenario())


def test_agent_drops_unknown_ids_and_caps_at_three() -> None:
    """Unknown datasource ids are skipped with a warning; hints cap at three."""

    async def scenario() -> None:
        agent = _llm_agent(
            *_inventory(),
            text="["
            '{"datasource_id": "ghost", "reason": "hallucinated"},'
            '{"datasource_id": "pricing", "reason": "owns price"},'
            '{"datasource_id": "premiums", "reason": "owns premium"},'
            '{"datasource_id": "cart", "reason": "owns cart"},'
            '{"datasource_id": "checkout", "reason": "extra"}'
            "]",
        )
        result = await agent.route(_request())
        assert [h.datasource_id for h in result.hints] == ["pricing", "premiums", "cart"]
        assert [h.rank for h in result.hints] == [1, 2, 3]
        assert result.strategy == "llm"

    asyncio.run(scenario())


def test_agent_malformed_llm_falls_back_to_blind() -> None:
    """Unparseable model output degrades to empty hints, never raises."""

    async def scenario() -> None:
        agent = _llm_agent(*_inventory(), text="not json at all")
        result = await agent.route(_request())
        assert result.hints == ()
        assert result.strategy == "llm"

    asyncio.run(scenario())


def test_agent_without_llm_stays_deterministic() -> None:
    """No LLM wired means the ranker decides and says so."""

    async def scenario() -> None:
        agent = build_repo_guiding_agent(ScriptedRepoInventory(*_inventory()))
        result = await agent.route(_request())
        assert result.hints[0].datasource_id == "checkout"
        assert result.strategy == "deterministic"

    asyncio.run(scenario())
