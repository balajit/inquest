"""Benchmark orchestration. Estate in, traces out; deterministic and resumable."""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import func, select

from inquest.code_intel.facts import CodeFactsService
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.search import CodeSearchDocument, CodeSearchService
from inquest.code_intel.tables import CodeTableLinkService
from inquest.evidence.fanout import (
    FannedOutEvidenceGateway,
    GatewayProviders,
    build_fanned_out_gateway,
)
from inquest.evidence.model import EvidenceRequest
from inquest.foundation.llm.interface import LlmCompletionPort
from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.intake.framing import extract_references
from inquest.profiles.model import ProfileStatus, SubjectRef, TenantProfile
from inquest.reasoning.model import TurnRequest
from inquest.reasoning.persistence.models import (
    ReasoningClaimRow,
    ReasoningMemoryRow,
    ReasoningTurnRow,
)
from inquest.reasoning.persistence.stores import DbClaimStore, DbMemoryStore, DbTurnStore
from inquest.reasoning.services import build_turn_loop_services
from inquest.routing.model import RepoEntry, RoutingReference, RoutingRequest
from inquest.routing.services import build_repo_guiding_agent
from inquest.runtime.checkout import CheckoutCorpus, read_checkout
from inquest.runtime.logs import InMemoryLogSearchService
from tests.benchmark.model import BenchQuestion
from tests.benchmark.trace import analyze_trace, diff_traces, normalize_trace
from tests.doubles import AllowAllGrants, PresetProfiles, ScriptedProvider
from tests.doubles.catalog_ports import ScriptedCatalog
from tests.doubles.fake_ledger import InMemoryLedger

logger = get_logger(__name__)

_TENANT = "bench"


def _utc_compact() -> str:
    import datetime

    return (
        datetime.datetime.now(datetime.UTC)
        .isoformat(timespec="seconds")
        .replace("-", "")
        .replace(":", "")
        .replace("+", "")
    )


def _activity_applicable(verdict: dict[str, object]) -> bool:
    """A verdict tests activity guidance only with hot hints and evidence to hit."""
    notes = str(verdict.get("notes", ""))
    return "no hot hints to test" not in notes and "no evidence to test" not in notes


def build_corpus(
    estate_root: str | Path, inventory: Sequence[RepoEntry], *, include_facts: bool = False
) -> tuple[CheckoutCorpus, dict[str, int]]:
    """Sweep each repo and merge into one corpus. Paths prefixed for provenance.

    facts_docs stay out by default: tree-sitter facts resolution segfaults on
    estate-scale corpora (every estate repo crashes, single files resolve fine —
    systemic, likely object lifetime across bridge threads). Re-enable when the
    parser is hardened; TABLE-via-facts stays explicitly uncovered until then.
    """
    root = Path(estate_root)
    documents: list[CodeSearchDocument] = []
    facts: list[object] = []
    ddl: list[object] = []
    skipped: list[str] = []
    per_repo: dict[str, int] = {}
    for entry in inventory:
        checkout = read_checkout(root / entry.repo_root)
        count = 0
        for document in checkout.documents:
            documents.append(
                CodeSearchDocument(path=f"{entry.repo_root}/{document.path}", text=document.text)
            )
            count += 1
        facts.extend(checkout.facts_docs if include_facts else [])
        ddl.extend(checkout.ddl_docs)
        skipped.extend(f"{entry.repo_root}/{path}" for path in checkout.skipped)
        per_repo[entry.repo_root] = count
    corpus = CheckoutCorpus(
        documents=tuple(documents),
        facts_docs=tuple(facts),  # type: ignore[arg-type]
        ddl_docs=tuple(ddl),  # type: ignore[arg-type]
        skipped=tuple(skipped),
    )
    return corpus, per_repo


def _references(query: str) -> tuple[RoutingReference, ...]:
    """Frame the query with C08 extraction; map refs to routing plain data."""
    return tuple(
        RoutingReference(kind=ref.kind, value=ref.value) for ref in extract_references(query)
    )


class BenchmarkHarness:
    """One wired stack per run. Scratch DBs, scripted provider, real corpus."""

    def __init__(
        self,
        estate_root: str | Path,
        inventory: Sequence[RepoEntry],
        *,
        router_llm: LlmCompletionPort | None = None,
    ) -> None:
        self._estate_root = Path(estate_root)
        self._inventory_entries = tuple(inventory)
        self._router_llm = router_llm
        self._pool = EnginePool(
            metadata_dsn="sqlite+aiosqlite:///:memory:",
            investigations_dsn="sqlite+aiosqlite:///:memory:",
        )
        self._ledger = InMemoryLedger()
        self._control = build_repo_guiding_agent(_ScriptedInventory(list(inventory)))

    async def setup(self) -> None:
        """Create scratch tables. Idempotent per harness."""
        async with self._pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)

    async def teardown(self) -> None:
        """Release the scratch pool."""
        await self._pool.dispose()

    def _gateway(self, corpus: CheckoutCorpus) -> FannedOutEvidenceGateway:
        providers = GatewayProviders(
            grants=AllowAllGrants(),
            code_search=CodeSearchService(),
            code_facts=CodeFactsService(),
            code_tables=CodeTableLinkService(),
            log_search=InMemoryLogSearchService(),
            catalog=ScriptedCatalog(tenant_id=_TENANT),
            corpus=corpus,
            scope=RevisionScope(repo_ref="bench-estate", revision="bench-1"),
            catalog_sources=(),
            diagnostic=None,
            diagnostic_sources=(),
        )
        return build_fanned_out_gateway(providers, ledger=self._ledger)

    def _loop(self, gateway: FannedOutEvidenceGateway):  # type: ignore[no-untyped-def]
        profiles = PresetProfiles(
            TenantProfile(
                tenant_id=_TENANT,
                name="default",
                subjects=(SubjectRef(datasource_id="bench", system="code"),),
                revision="rev-1",
                status=ProfileStatus.ACTIVE,
            )
        )
        return build_turn_loop_services(
            provider=ScriptedProvider(content='{"action": "abstain"}'),
            memory=DbMemoryStore(self._pool),
            evidence=gateway,
            profiles=profiles,
            turns=DbTurnStore(self._pool),
            claims=DbClaimStore(self._pool),
            router=build_repo_guiding_agent(
                _ScriptedInventory(list(self._inventory_entries)), llm=self._router_llm
            ),
        )

    async def _row_counts(self) -> dict[str, int]:
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            out = {}
            for name, row in (
                ("turn", ReasoningTurnRow),
                ("memory", ReasoningMemoryRow),
                ("claim", ReasoningClaimRow),
            ):
                out[name] = (
                    await session.execute(select(func.count()).select_from(row))
                ).scalar_one()
            return out

    async def run_question(
        self, question: BenchQuestion, corpus: CheckoutCorpus, run_id: str
    ) -> dict[str, object]:
        """Route, turn, pull, snapshot. One full deterministic pass."""
        started = time.perf_counter()
        references = _references(question.query)
        route_request = RoutingRequest(
            tenant_id=_TENANT,
            frame_id=f"frm-bench-{question.id}",
            kind=question.kind,
            references=references,
            query=question.query,
        )
        control = await self._control.route(route_request)

        gateway = self._gateway(corpus)
        loop = self._loop(gateway)
        investigation_id = f"i-bench-{run_id}-{question.id}"
        turn_request = TurnRequest(
            tenant_id=_TENANT,
            investigation_id=investigation_id,
            frame_id=f"frm-bench-{question.id}",
            frame_version="v2",
            kind=question.kind,
            references=references,
            query=question.query,
        )
        db_before = await self._row_counts()
        ledger_before = len(self._ledger.entries)
        turn_started = time.perf_counter()
        result = await loop.run_turn(turn_request)
        turn_ms = (time.perf_counter() - turn_started) * 1000.0
        evidence_started = time.perf_counter()
        pulled = await gateway.retrieve(
            EvidenceRequest(
                tenant_id=_TENANT,
                query=question.query,
                scope_hints=result.scope_hints,
            )
        )
        evidence_ms = (time.perf_counter() - evidence_started) * 1000.0
        db_after = await self._row_counts()
        ledger_slice = self._ledger.entries[ledger_before:]
        total_ms = (time.perf_counter() - started) * 1000.0
        return {
            "run_id": run_id,
            "question": question.model_dump(mode="json"),
            "routing": {
                "hints": [hint.model_dump(mode="json") for hint in result.scope_hints],
                "strategy": result.routing_strategy,
                "inventory_digest": control.inventory_digest,
                "control": {
                    "hints": [hint.model_dump(mode="json") for hint in control.hints],
                    "strategy": control.strategy,
                    "inventory_digest": control.inventory_digest,
                },
            },
            "evidence": {
                "entries": [
                    {"ref": row.ref, "source": row.source.value, "datasource": row.datasource_id}
                    for row in pulled.entries
                ],
                "total": pulled.total,
                "truncated": pulled.truncated,
                "misses": [miss.model_dump(mode="json") for miss in pulled.misses],
            },
            "turn": {
                "action": result.action.value,
                "done": result.done,
                "note": result.note,
                "claim": result.claim is not None,
            },
            "db": {"before": db_before, "after": db_after},
            "ledger": [
                {
                    "operation": entry.operation,
                    "elapsed_s": entry.elapsed_s,
                    "ok": entry.ok,
                    "tokens": entry.tokens,
                    "rows": entry.rows,
                }
                for entry in ledger_slice
            ],
            "timings_ms": {
                "turn": turn_ms,
                "evidence": evidence_ms,
                "total": total_ms,
            },
            "environment": {
                "corpus": "bench-estate",
                "revision": "bench-1",
                "facts_docs": "excluded",
                "router": "llm" if self._router_llm is not None else "deterministic",
            },
        }


class _ScriptedInventory:
    """In-memory inventory for the harness. Corpus file stays the source of truth."""

    def __init__(self, entries: list[RepoEntry], tenant_id: str = _TENANT) -> None:
        from tests.doubles import ScriptedRepoInventory

        self._inner = ScriptedRepoInventory(*entries, tenant_id=tenant_id)

    async def list_repos(self, tenant_id: str):  # type: ignore[no-untyped-def]
        return await self._inner.list_repos(tenant_id)

    async def add_or_update(self, tenant_id: str, entry: RepoEntry) -> None:
        return await self._inner.add_or_update(tenant_id, entry)

    async def remove(self, tenant_id: str, repo_root: str) -> None:
        return await self._inner.remove(tenant_id, repo_root)


def run_benchmark(
    questions: list[BenchQuestion],
    inventory: list[RepoEntry],
    estate_root: str | Path,
    corpus: CheckoutCorpus,
    runs: int = 2,
    router_llm: LlmCompletionPort | None = None,
) -> dict[str, object]:
    """Run every question twice; determinism gate plus verdicts. Async entry below."""
    import asyncio

    async def _run() -> dict[str, object]:
        run_started = time.time()
        run_id = uuid.uuid4().hex[:8]
        harness = BenchmarkHarness(estate_root, inventory, router_llm=router_llm)
        await harness.setup()
        try:
            traces: list[dict[str, object]] = []
            verdicts: list[dict[str, object]] = []
            skipped: list[dict[str, str]] = []
            inventory_ids = {ds for entry in inventory for ds in entry.datasource_ids}
            for question in questions:
                if question.expected_services_top_k and set(
                    question.expected_services_top_k
                ).isdisjoint(inventory_ids):
                    skipped.append({"id": question.id, "reason": "out-of-corpus"})
                    continue
                passes: list[dict[str, object]] = []
                for attempt in range(runs):
                    passes.append(
                        await harness.run_question(question, corpus, f"{run_id}-{attempt}")
                    )
                for extra in passes[1:]:
                    differing = diff_traces(normalize_trace(passes[0]), normalize_trace(extra))
                    if differing["differing"]:
                        verdicts.append(
                            {
                                "question_id": question.id,
                                "passed": False,
                                "checks": {"deterministic": False},
                                "notes": f"nondeterministic: {differing['differing'][:3]}",
                            }
                        )
                        break
                else:
                    verdict = analyze_trace(passes[0], question)
                    verdicts.append(verdict.model_dump(mode="json"))
                traces.append(passes[0])
            hint_hits = [v for v in verdicts if v.get("checks", {}).get("top_k_hit") is True]
            hint_applicable = [
                v for v in verdicts if v.get("checks", {}).get("top_k_hit") is not None
            ]
            activity_hits = [
                v
                for v in verdicts
                if v.get("checks", {}).get("activity_hint_hit") is True and _activity_applicable(v)
            ]
            activity_applicable = [v for v in verdicts if _activity_applicable(v)]
            summary = {
                "total": len(questions),
                "passed": sum(1 for v in verdicts if v.get("passed") is True),
                "failed": sum(1 for v in verdicts if v.get("passed") is False),
                "skipped": len(skipped),
                "pending_evidence": sum(
                    1
                    for v in verdicts
                    if "evidence expectations pending" in str(v.get("notes", ""))
                ),
                "hint_hit_rate": (
                    len(hint_hits) / len(hint_applicable) if hint_applicable else None
                ),
                "activity_hint_hit_rate": (
                    len(activity_hits) / len(activity_applicable) if activity_applicable else None
                ),
                "total_ms": (time.time() - run_started) * 1000.0,
            }
            return {
                "run_id": run_id,
                "traces": traces,
                "verdicts": verdicts,
                "skipped": skipped,
                "summary": summary,
            }
        finally:
            await harness.teardown()

    return asyncio.run(_run())


__all__ = ["BenchmarkHarness", "build_corpus", "run_benchmark"]
