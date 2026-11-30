"""C02 slice-3 tests: turn loop behavior over scripted ports and sqlite stores."""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from inquest.evidence.model import EvidenceRow, EvidenceSource
from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError
from inquest.profiles.model import SubjectRef, TenantProfile
from inquest.reasoning.compiler import ContextCompilerService, compile_context
from inquest.reasoning.config import ReasoningConfig
from inquest.reasoning.loop import (
    TurnLoopService,
    normalize_confidence,
    render_prompt,
    summarize_provability,
)
from inquest.reasoning.model import (
    AgentAction,
    ClaimDraft,
    ClaimProposal,
    CompileRequest,
    FaultCause,
    MemoryWriteProposal,
    ProvabilityStatus,
    TurnRequest,
)
from inquest.reasoning.persistence.stores import DbClaimStore, DbTurnStore
from inquest.routing.model import (
    DatasourceSignalsPort,
    RepoEntry,
    RepoGuidingAgentPort,
    RepoHint,
    RoutingDecision,
)
from inquest.routing.persistence.stores import DbRoutingDecisionStore
from tests.doubles import (
    PresetProfiles,
    ScriptedDatasourceSignals,
    ScriptedEvidence,
    ScriptedMemory,
    ScriptedProvider,
    ScriptedRepoGuidingAgent,
)


def _profile() -> TenantProfile:
    return TenantProfile(
        tenant_id="t",
        name="default",
        revision="r1",
        subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
    )


def _row(source: EvidenceSource, ref: str, snippet: str) -> EvidenceRow:
    return EvidenceRow(tenant_id="t", source=source, datasource_id="shop", ref=ref, snippet=snippet)


def _orders_rows() -> tuple[EvidenceRow, ...]:
    return (
        _row(EvidenceSource.TABLE, "orders", "orders id offer_id"),
        _row(EvidenceSource.CATALOG, "product", "product id offer_id"),
        _row(EvidenceSource.ROW, "orders:28000", "id=1 offer_id=28000 orders"),
    )


async def _pool() -> EnginePool:
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)
    return pool


def _request(turn_index: int = 0, query: str = "", investigation_id: str = "i") -> TurnRequest:
    return TurnRequest(
        tenant_id="t",
        investigation_id=investigation_id,
        frame_id="f",
        frame_version="v1",
        turn_index=turn_index,
        query=query,
    )


def _service(
    provider: ScriptedProvider,
    pool: EnginePool,
    rows: tuple[EvidenceRow, ...] | None = None,
    memory: ScriptedMemory | None = None,
    config: ReasoningConfig | None = None,
    router: RepoGuidingAgentPort | None = None,
    routing_control: RepoGuidingAgentPort | None = None,
    routing_decisions: DbRoutingDecisionStore | None = None,
    signals: DatasourceSignalsPort | None = None,
) -> tuple[TurnLoopService, DbTurnStore, DbClaimStore, ScriptedMemory]:
    mem = memory if memory is not None else ScriptedMemory()
    service = TurnLoopService(
        provider=provider,
        compiler=ContextCompilerService(),
        memory=mem,
        evidence=ScriptedEvidence(*(_orders_rows() if rows is None else rows)),
        profiles=PresetProfiles(_profile()),
        turns=DbTurnStore(pool),
        claims=DbClaimStore(pool),
        config=config or ReasoningConfig(),
        router=router,
        routing_control=routing_control,
        routing_decisions=routing_decisions,
        signals=signals,
    )
    return service, DbTurnStore(pool), DbClaimStore(pool), mem


def _complete(action: str, **fields: object) -> str:
    return json.dumps({"action": action, **fields})


def test_abstain_records_turn_and_transcript() -> None:
    """Abstain stores the turn row and the immutable per-turn transcript."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            service, turns, _, mem = _service(
                ScriptedProvider(_complete("abstain", done=False)), pool
            )
            result = await service.run_turn(_request())
            assert result.action is AgentAction.ABSTAIN and result.done is False
            assert len(await turns.list_for_investigation("t", "i")) == 1
            entries = await mem.read("t", "i")
            assert [entry.key for entry in entries if entry.key == "working:turn:0"]
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_budget_max_turns_stops_without_record() -> None:
    """Exhausted turn budget returns done without writing another row."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            service, turns, _, _ = _service(
                ScriptedProvider(_complete("abstain", done=False)),
                pool,
                config=ReasoningConfig(max_turns=1),
            )
            first = await service.run_turn(_request(turn_index=0))
            assert first.done is False
            second = await service.run_turn(_request(turn_index=1))
            assert second.done is True and "budget" in second.note
            assert len(await turns.list_for_investigation("t", "i")) == 1
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_token_ceiling_stops() -> None:
    """Spent tokens at the ceiling halt the next turn unrecorded."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            service, turns, _, _ = _service(
                ScriptedProvider(_complete("abstain"), tokens_used=10),
                pool,
                config=ReasoningConfig(token_ceiling=5),
            )
            await service.run_turn(_request(turn_index=0))
            second = await service.run_turn(_request(turn_index=1))
            assert second.done is True and "tokens" in second.note
            assert len(await turns.list_for_investigation("t", "i")) == 1
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_provider_failure_halts_with_kind() -> None:
    """Typed provider failure records the halt and drafts nothing."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            for index, (failure, kind) in enumerate(
                [
                    (ResiliencyError(FailureKind.TIMEOUT, "down"), "timeout"),
                    (AuthFailedError("bad creds"), "auth_failed"),
                ]
            ):
                service, turns, claims, _ = _service(ScriptedProvider(failure=failure), pool)
                result = await service.run_turn(_request(investigation_id=f"halt-{index}"))
                assert result.done is True and result.claim is None
                recorded = await turns.list_for_investigation("t", f"halt-{index}")
                assert recorded[-1].error_kind == kind
                assert await claims.list_for_investigation("t", f"halt-{index}") == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_replay_returns_recorded_without_rerun() -> None:
    """Same turn twice executes once; the second call returns the record."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            provider = ScriptedProvider(_complete("abstain", done=False))
            service, turns, _, _ = _service(provider, pool)
            first = await service.run_turn(_request(turn_index=0))
            second = await service.run_turn(_request(turn_index=0))
            assert first == second
            assert len(provider.executed) == 1
            assert len(await turns.list_for_investigation("t", "i")) == 1
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_malformed_and_unknown_proposals_continue() -> None:
    """Bad JSON and unknown actions abstain with a note; the run survives."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            for index, (content, note) in enumerate(
                [
                    ("not json {", "malformed proposal"),
                    (_complete("teleport"), "unknown action"),
                ]
            ):
                investigation_id = f"bad-{index}"
                service, _, _, mem = _service(ScriptedProvider(content), pool)
                result = await service.run_turn(_request(investigation_id=investigation_id))
                assert result.action is AgentAction.ABSTAIN
                assert result.done is False and result.note == note
                assert any(
                    entry.key == "working:turn:0" for entry in await mem.read("t", investigation_id)
                )
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_write_memory_planner_keeps_bookkeeping() -> None:
    """Agent agenda lands; loop-owned visited refs survive the write."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            mem = ScriptedMemory()
            service, _, _, _ = _service(
                ScriptedProvider(
                    _complete(
                        "write_memory",
                        region="planner",
                        agenda=[{"item": "check product", "for_hypotheses": []}],
                        focus_terms=["product"],
                        last_turn_summary="saw orders",
                        visited_refs=["forged"],
                    )
                ),
                pool,
                memory=mem,
            )
            result = await service.run_turn(_request())
            assert result.action is AgentAction.WRITE_MEMORY
            stored = {entry.key: entry for entry in await mem.read("t", "i")}
            payload = json.loads(stored["planner"].payload)
            assert payload["agenda"][0]["item"] == "check product"
            assert payload["focus_terms"] == ["product"]
            assert "forged" not in payload["visited_refs"]
            assert "orders" in payload["visited_refs"]
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_write_memory_working_normalizes_and_prunes() -> None:
    """0.85 becomes high with raw kept; nonsense records drop with a note."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            service, _, _, mem = _service(
                ScriptedProvider(
                    _complete(
                        "write_memory",
                        region="working",
                        hypotheses=[
                            {"id": "h1", "statement": "typo", "confidence": "0.85"},
                            {"id": "h2", "statement": "stale", "confidence": "medium"},
                            {"id": "h3", "statement": "ghost", "confidence": "nonsense"},
                        ],
                    )
                ),
                pool,
            )
            result = await service.run_turn(_request())
            assert result.action is AgentAction.WRITE_MEMORY
            assert "h3" in result.note
            stored = {entry.key: entry for entry in await mem.read("t", "i")}
            saved = json.loads(stored["working"].payload)["hypotheses"]
            by_id = {item["id"]: item for item in saved}
            assert by_id["h1"]["confidence"] == "high"
            assert by_id["h1"]["confidence_raw"] == "0.85"
            assert by_id["h2"]["confidence"] == "medium"
            assert "h3" not in by_id
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_dangling_agenda_refs_refuse() -> None:
    """Agenda items pointing at unknown hypotheses refuse the write."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            mem = ScriptedMemory()
            service, _, _, _ = _service(
                ScriptedProvider(
                    _complete(
                        "write_memory",
                        region="planner",
                        agenda=[{"item": "check x", "for_hypotheses": ["ghost"]}],
                    )
                ),
                pool,
                memory=mem,
            )
            result = await service.run_turn(_request())
            assert result.action is AgentAction.ABSTAIN
            assert "dangling agenda refs" in result.note
            stored = {entry.key: entry for entry in await mem.read("t", "i")}
            assert json.loads(stored["planner"].payload)["agenda"] == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_claim_cited_partial_uncited() -> None:
    """Citations against this turn's evidence grade the claim; counts accumulate."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            cited = _complete(
                "draft_claim",
                statement="orders missing",
                citations=[{"source": "table", "datasource_id": "shop", "ref": "orders"}],
            )
            partial = _complete(
                "draft_claim",
                statement="mixed",
                citations=[
                    {"source": "table", "datasource_id": "shop", "ref": "orders"},
                    {"source": "table", "datasource_id": "shop", "ref": "ghost"},
                ],
            )
            bare = _complete("draft_claim", statement="hunch")
            service, _, claims, mem = _service(ScriptedProvider(cited), pool)
            first = await service.run_turn(_request(turn_index=0))
            assert first.claim is not None
            assert first.claim.provability.value == "cited"
            service._provider = ScriptedProvider(partial)
            second = await service.run_turn(_request(turn_index=1))
            assert second.claim is not None
            assert second.claim.provability.value == "partial"
            assert "ghost" in second.note
            service._provider = ScriptedProvider(bare)
            third = await service.run_turn(_request(turn_index=2))
            assert third.claim is not None
            assert third.claim.provability.value == "uncited"
            stored = {entry.key: entry for entry in await mem.read("t", "i")}
            assert json.loads(stored["planner"].payload)["provability"] == {
                "cited": 1,
                "partial": 1,
                "uncited": 1,
            }
            assert [
                claim.provability.value for claim in await claims.list_for_investigation("t", "i")
            ] == [
                "cited",
                "partial",
                "uncited",
            ]
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_pull_evidence_merges_visited() -> None:
    """An agent pull records refs without recompiling this turn."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            service, _, _, mem = _service(
                ScriptedProvider(_complete("pull_evidence", query_terms=["product"])),
                pool,
            )
            result = await service.run_turn(_request())
            assert result.action is AgentAction.PULL_EVIDENCE
            assert "rows=1" in result.note
            stored = {entry.key: entry for entry in await mem.read("t", "i")}
            assert "product" in json.loads(stored["planner"].payload)["visited_refs"]
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_transcript_capped() -> None:
    """Per-turn transcript stores the completion up to the ceiling."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            long_text = _complete("abstain", done=False) + "x" * 9000
            service, _, _, mem = _service(ScriptedProvider(long_text), pool)
            result = await service.run_turn(_request())
            assert result.action is AgentAction.ABSTAIN
            stored = {entry.key: entry for entry in await mem.read("t", "i")}
            assert len(stored["working:turn:0"].payload) == 4096
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_missing_profile_fails_fast() -> None:
    """No tenant profile is misconfiguration, not an empty turn."""
    from inquest.reasoning.loop import TurnError

    async def scenario() -> None:
        pool = await _pool()
        try:
            service = TurnLoopService(
                provider=ScriptedProvider(_complete("abstain")),
                compiler=ContextCompilerService(),
                memory=ScriptedMemory(),
                evidence=ScriptedEvidence(*_orders_rows()),
                profiles=PresetProfiles(),
                turns=DbTurnStore(pool),
                claims=DbClaimStore(pool),
            )
            with pytest.raises(TurnError, match="no profile"):
                await service.run_turn(_request())
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_normalize_confidence_buckets() -> None:
    """Numerics bucket at 0.4/0.7; words map; garbage returns None."""
    assert normalize_confidence("0.85")[0].value == "high"
    assert normalize_confidence("70%")[0].value == "medium"
    assert normalize_confidence("0.4")[0].value == "medium"
    assert normalize_confidence("highly confident")[0].value == "high"
    assert normalize_confidence("unlikely")[0].value == "low"
    assert normalize_confidence("nonsense") is None


def test_render_prompt_is_deterministic() -> None:
    """Golden prompt shape: instructions, sections, absences, truncation flag."""
    from inquest.evidence.model import EvidenceResult, MissedSource

    request = CompileRequest(
        tenant_id="t",
        investigation_id="i",
        frame_id="f",
        frame_version="v1",
        evidence=EvidenceResult(
            entries=_orders_rows(),
            misses=(MissedSource(source=EvidenceSource.LOG, reason="empty"),),
            total=3,
        ),
        profile=_profile(),
        limit=50,
    )
    first = render_prompt(compile_context(request))
    assert render_prompt(compile_context(request)) == first
    assert "Respond with exactly one JSON object" in first
    assert "[absence:log]" in first


def test_summarize_provability_counts() -> None:
    """Run account tallies claims by status."""
    claims = [
        ClaimDraft(
            tenant_id="t",
            investigation_id="i",
            statement="a",
            provability=ProvabilityStatus.CITED,
        ),
        ClaimDraft(
            tenant_id="t",
            investigation_id="i",
            statement="b",
            provability=ProvabilityStatus.CITED,
        ),
        ClaimDraft(
            tenant_id="t",
            investigation_id="i",
            statement="c",
            provability=ProvabilityStatus.UNCITED,
        ),
    ]
    assert summarize_provability(claims) == {"cited": 2, "partial": 0, "uncited": 1}


def test_claim_may_cite_merged_member_ref() -> None:
    """Merged member rows were pulled too, so citing them is honest."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            rows = (
                _row(EvidenceSource.TABLE, "orders", "orders id"),
                _row(EvidenceSource.ROW, "orders:1", "id=1 orders"),
            )
            proposal = _complete(
                "draft_claim",
                statement="live row",
                citations=[{"source": "row", "datasource_id": "shop", "ref": "orders:1"}],
            )
            service, _, _, _ = _service(ScriptedProvider(proposal), pool, rows)
            result = await service.run_turn(_request())
            assert result.claim is not None
            assert result.claim.provability.value == "cited"
            assert result.claim.citations[0].ref == "orders:1"
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_claim_proposal_validation() -> None:
    """Claim and memory proposals validate shapes; unknown keys strip."""
    assert ClaimProposal(statement="x").citations == ()
    with pytest.raises(ValidationError):
        ClaimProposal(statement="")
    stripped = MemoryWriteProposal(region="planner", visited_refs=["y"])  # type: ignore[call-arg]
    assert not hasattr(stripped, "visited_refs")
    assert stripped.region == "planner"


def test_route_hint_persists_engine_and_control_rows() -> None:
    """Agentic turn writes one row per engine; hints come from the engine of record."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            record = ScriptedRepoGuidingAgent(
                RepoHint(repo_root="acme-shop", rank=1, reason="judge reads trace"),
                strategy="llm",
                inventory=(
                    RepoEntry(
                        repo_root="acme-shop",
                        service_names=("checkout-handler",),
                        datasource_ids=("shop",),
                    ),
                ),
            )
            control = ScriptedRepoGuidingAgent(
                RepoHint(repo_root="acme-price", rank=1, reason="ranker reads refs"),
                inventory=(
                    RepoEntry(
                        repo_root="acme-price",
                        service_names=("pricing-engine",),
                        datasource_ids=("pricing",),
                    ),
                ),
            )
            store = DbRoutingDecisionStore(pool)
            service, _, _, _ = _service(
                ScriptedProvider(_complete("abstain", done=False)),
                pool,
                router=record,
                routing_control=control,
                routing_decisions=store,
            )
            result = await service.run_turn(_request(investigation_id="i-route"))
            assert result.action is AgentAction.ABSTAIN
            assert result.routing_strategy == "llm"
            assert [hint.datasource_id for hint in result.scope_hints] == ["shop"]
            assert len(record.calls) == 1 and len(control.calls) == 1
            rows = await store.list_for_investigation("t", "i-route")
            assert [(row.turn_index, row.strategy) for row in rows] == [
                (0, "deterministic"),
                (0, "llm"),
            ]
            by_strategy = {row.strategy: row for row in rows}
            assert [hint.repo_root for hint in by_strategy["llm"].hints] == ["acme-shop"]
            assert [hint.repo_root for hint in by_strategy["deterministic"].hints] == ["acme-price"]
            assert (
                by_strategy["llm"].inventory_digest == by_strategy["deterministic"].inventory_digest
            )
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_route_hint_continues_when_decision_store_fails() -> None:
    """A failing decision store degrades to unwritten; the turn still completes."""

    class _FailingDecisions(DbRoutingDecisionStore):
        async def record(self, decision: RoutingDecision) -> RoutingDecision:
            raise ResiliencyError("store down", kind=FailureKind.UNAVAILABLE)

    async def scenario() -> None:
        pool = await _pool()
        try:
            record = ScriptedRepoGuidingAgent(
                RepoHint(repo_root="acme-shop", rank=1, reason="judge reads trace"),
                strategy="llm",
                inventory=(
                    RepoEntry(
                        repo_root="acme-shop",
                        service_names=("checkout-handler",),
                        datasource_ids=("shop",),
                    ),
                ),
            )
            service, _, _, _ = _service(
                ScriptedProvider(_complete("abstain", done=False)),
                pool,
                router=record,
                routing_decisions=_FailingDecisions(pool),
            )
            result = await service.run_turn(_request(investigation_id="i-blind"))
            assert result.action is AgentAction.ABSTAIN
            assert len(record.calls) == 1
        finally:
            await pool.dispose()

    asyncio.run(scenario())


class _RecordingRouter:
    """Guiding fake that records the signals map the loop passed through."""

    def __init__(self) -> None:
        self.inner = ScriptedRepoGuidingAgent(
            RepoHint(repo_root="acme-shop", rank=1, reason="judge reads trace"),
            inventory=(
                RepoEntry(
                    repo_root="acme-shop",
                    service_names=("checkout-handler",),
                    datasource_ids=("shop",),
                ),
            ),
        )
        self.seen: list[object] = []

    async def route(self, request: object) -> object:
        return await self.inner.route(request)  # type: ignore[arg-type]

    async def resolve_scope(self, tenant_id: str, hints: object, signals: object = None) -> object:
        self.seen.append(signals)
        return await self.inner.resolve_scope(tenant_id, hints)  # type: ignore[arg-type]


def test_route_hint_passes_live_signals_to_resolve_scope() -> None:
    """The loop hands the fetched signals map to scope ordering."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            from inquest.routing.model import DatasourceRouteSignals

            ports = ScriptedDatasourceSignals()
            ports.seed("shop", DatasourceRouteSignals(verified=True, hot=True))
            router = _RecordingRouter()
            service, _, _, _ = _service(
                ScriptedProvider(_complete("abstain", done=False)),
                pool,
                router=router,  # type: ignore[arg-type]
                signals=ports,
            )
            result = await service.run_turn(_request(investigation_id="i-signals"))
            assert result.action is AgentAction.ABSTAIN
            assert [hint.datasource_id for hint in result.scope_hints] == ["shop"]
            assert router.seen == [{"shop": DatasourceRouteSignals(verified=True, hot=True)}]
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_route_hint_degrades_to_unsigned_when_signals_fail() -> None:
    """A failing signals port degrades to unsigned ordering; the turn completes."""

    class _BombSignals(ScriptedDatasourceSignals):
        async def signals_for_tenant(self, tenant_id: str) -> object:
            _ = tenant_id
            raise RuntimeError("signals gone")

    async def scenario() -> None:
        pool = await _pool()
        try:
            router = _RecordingRouter()
            service, _, _, _ = _service(
                ScriptedProvider(_complete("abstain", done=False)),
                pool,
                router=router,  # type: ignore[arg-type]
                signals=_BombSignals(),
            )
            result = await service.run_turn(_request(investigation_id="i-unsigned"))
            assert result.action is AgentAction.ABSTAIN
            assert [hint.datasource_id for hint in result.scope_hints] == ["shop"]
            assert router.seen == [None]
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_completed_turn_carries_classification() -> None:
    """Classify-then-prompt: the planner renders the verdict; replay returns it recorded."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            provider = ScriptedProvider(_complete("abstain", done=False))
            service, _, _, _ = _service(
                provider,
                pool,
                rows=(_row(EvidenceSource.LOG, "hop-2", "session is null after hop 2"),),
            )
            result = await service.run_turn(_request())
            assert result.action is AgentAction.ABSTAIN
            assert result.classification is not None
            assert result.classification.primary is FaultCause.SESSION
            assert result.classification.primary_facts == ("hop-2",)
            prompt = provider.executed[0].messages[-1].content
            assert "classification: primary=session facts=hop-2" in prompt
            replayed = await service.run_turn(_request())
            assert replayed.classification == result.classification
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_halted_turn_carries_no_classification() -> None:
    """A provider halt drafts nothing and classifies nothing."""

    async def scenario() -> None:
        pool = await _pool()
        try:
            service, _, _, _ = _service(
                ScriptedProvider("", failure=ResiliencyError(FailureKind.TIMEOUT, "down")),
                pool,
            )
            result = await service.run_turn(_request())
            assert result.action is AgentAction.ABSTAIN and result.done is True
            assert result.classification is None
        finally:
            await pool.dispose()

    asyncio.run(scenario())
