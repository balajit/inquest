"""Agent turn loop. Closed actions, budgets, halt doctrine, idempotent replay.

One turn: budget gate, idempotency check, load memory and profile, pull
evidence, compile context, call the provider, parse one action, execute it
through ports, record turn plus memory plus transcript. The loop never judges;
it validates, executes, and records. Judgment belongs to the agent.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping

from inquest.evidence.model import EvidenceGatewayPort, EvidenceRequest
from inquest.foundation.context import scoped
from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import AuthFailedError, FailureKind, ResiliencyError
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.model import ProfilePort, TenantProfile
from inquest.reasoning.classifier import (
    _citable_refs,
    attach_classification,
    build_replay_record,
    classify,
)
from inquest.reasoning.config import ReasoningConfig
from inquest.reasoning.model import (
    AgentAction,
    ClaimDraft,
    ClaimProposal,
    ClassificationResult,
    CompiledContext,
    CompileRequest,
    ContextCompilerPort,
    HypothesisConfidence,
    HypothesisStatus,
    MemoryEntry,
    MemoryPort,
    MemoryWriteProposal,
    PlannerState,
    ProvabilityStatus,
    ProviderCompletion,
    ProviderMessage,
    ProviderPort,
    ProviderPrompt,
    PullProposal,
    TurnRecord,
    TurnRequest,
    TurnResult,
    WorkingHypothesis,
)
from inquest.reasoning.persistence.stores import DbClaimStore, DbTurnStore
from inquest.routing.model import (
    DatasourceRouteSignals,
    DatasourceSignalsPort,
    RepoGuidingAgentPort,
    RepoHint,
    RoutingDecision,
    RoutingRequest,
    RoutingResult,
    ScopeHint,
)
from inquest.routing.persistence.stores import DbRoutingDecisionStore

logger = get_logger(__name__)

_TRANSCRIPT_CHARS = 4096
_MAX_VISITED_REFS = 500
_PLANNER_KEY = "planner"
_WORKING_KEY = "working"

_HIGH_WORDS = frozenset({"confident", "certain", "sure", "high", "strong", "definitely"})
_LOW_WORDS = frozenset({"uncertain", "unsure", "weak", "low", "guess", "doubt", "unlikely"})
_MEDIUM_WORDS = frozenset({"moderate", "medium", "likely", "possible", "maybe"})

_ABSTAIN_INSTRUCTIONS = (
    "Respond with exactly one JSON object, no other text. "
    'Actions: {"action": "pull_evidence", "query_terms": [...]}, '
    '{"action": "write_memory", "region": "planner|working", ...}, '
    '{"action": "draft_claim", "statement": ..., "citations": [...], "orientation_only": ...}, '
    '{"action": "abstain", "done": true|false}. '
    "Cite only rows from the context below; never invent references."
)


class TurnError(ValueError):
    """Loop misconfiguration or corrupt stored state. Fails fast, never retried."""


def normalize_confidence(expression: str) -> tuple[HypothesisConfidence, str] | None:
    """Map an agent confidence expression onto the closed vocabulary.

    Numerics bucket at 0.4/0.7 (inclusive upward); words match case-insensitively
    high, then low, then medium so "unlikely" does not read as "likely".
    Unparseable expressions return None; the record is refused, never defaulted.
    """
    raw = expression.strip()
    try:
        value = float(raw.rstrip("%")) / (100.0 if raw.endswith("%") else 1.0)
        if value < 0.4:
            return HypothesisConfidence.LOW, raw
        if value <= 0.7:
            return HypothesisConfidence.MEDIUM, raw
        return HypothesisConfidence.HIGH, raw
    except ValueError:
        pass
    lowered = raw.lower()
    if any(word in lowered for word in _HIGH_WORDS):
        return HypothesisConfidence.HIGH, raw
    if any(word in lowered for word in _LOW_WORDS):
        return HypothesisConfidence.LOW, raw
    if any(word in lowered for word in _MEDIUM_WORDS):
        return HypothesisConfidence.MEDIUM, raw
    return None


def render_prompt(compiled: CompiledContext) -> str:
    """Render one provider prompt. Pure function of compiled context."""
    lines = [_ABSTAIN_INSTRUCTIONS, "", f"frame={compiled.frame_id}@{compiled.frame_version}"]
    for section in compiled.sections:
        lines.append(f"[{section.label}] ({section.provenance}) {section.excerpt}")
    for absence in compiled.absences:
        lines.append(f"[{absence.label}] {absence.provenance} {absence.excerpt}")
    if compiled.truncated:
        lines.append("[truncated] context hit the section ceiling")
    return "\n".join(lines)


def summarize_provability(claims: list[ClaimDraft]) -> dict[str, int]:
    """Count claims by provability status. Pure function for the run account."""
    summary = {"cited": 0, "partial": 0, "uncited": 0}
    for claim in claims:
        summary[claim.provability.value] += 1
    return summary


class TurnLoopService:
    """Execute agent turns through ports. Failures halt; replays return recorded."""

    def __init__(
        self,
        provider: ProviderPort,
        compiler: ContextCompilerPort,
        memory: MemoryPort,
        evidence: object,
        profiles: ProfilePort,
        turns: DbTurnStore,
        claims: DbClaimStore,
        config: ReasoningConfig | None = None,
        router: RepoGuidingAgentPort | None = None,
        routing_control: RepoGuidingAgentPort | None = None,
        routing_decisions: DbRoutingDecisionStore | None = None,
        signals: DatasourceSignalsPort | None = None,
    ) -> None:
        if not isinstance(evidence, EvidenceGatewayPort):
            raise TurnError("evidence must implement EvidenceGatewayPort")
        self._provider = provider
        self._compiler = compiler
        self._memory = memory
        self._evidence: EvidenceGatewayPort = evidence
        self._profiles = profiles
        self._turns = turns
        self._claims = claims
        self._config = config or ReasoningConfig()
        self._router = router
        self._routing_control = routing_control
        self._routing_decisions = routing_decisions
        self._signals = signals

    @traced("reasoning.turn.run")
    @timed("reasoning.turn.run")
    async def run_turn(self, request: TurnRequest) -> TurnResult:
        """Run one turn: gates, evidence, provider, one action, records."""
        with scoped(tenant=request.tenant_id, investigation=request.investigation_id):
            return await self._run_turn(request)

    async def _run_turn(self, request: TurnRequest) -> TurnResult:
        """Run one turn: gates, evidence, provider, one action, records."""
        logger.debug(
            "reasoning turn requested tenant_id=%s investigation_id=%s turn_index=%d",
            request.tenant_id,
            request.investigation_id,
            request.turn_index,
        )
        replayed = await self._turns.get(
            request.tenant_id, request.investigation_id, request.turn_index
        )
        if replayed is not None:
            claim = await self._claims.get(
                request.tenant_id, request.investigation_id, request.turn_index
            )
            return TurnResult(
                tenant_id=replayed.tenant_id,
                investigation_id=replayed.investigation_id,
                turn_index=replayed.turn_index,
                action=replayed.action,
                done=replayed.done,
                note=replayed.note,
                claim=claim,
                classification=replayed.classification,
            )
        turns = await self._turns.list_for_investigation(
            request.tenant_id, request.investigation_id
        )
        if len(turns) >= self._config.max_turns:
            return self._finish(
                request, AgentAction.ABSTAIN, True, "budget exhausted: max_turns", None
            )
        spent = await self._turns.tokens_for_investigation(
            request.tenant_id, request.investigation_id
        )
        if spent >= self._config.token_ceiling:
            return self._finish(
                request, AgentAction.ABSTAIN, True, "budget exhausted: tokens", None
            )
        profile = await run_blocking(self._pick_profile, request.tenant_id)
        planner, working = await self._load_memory(request)
        hints, repo_hints, routing_strategy = await self._route_hint(request)
        evidence = await self._evidence.retrieve(
            EvidenceRequest(
                tenant_id=request.tenant_id,
                query=request.query,
                limit=request.limit,
                scope_hints=hints,
            )
        )
        planner = await self._remember_pulls(
            request, planner, [row.ref for row in evidence.entries]
        )
        compiled = await self._compiler.compile(
            CompileRequest(
                tenant_id=request.tenant_id,
                investigation_id=request.investigation_id,
                frame_id=request.frame_id,
                frame_version=request.frame_version,
                evidence=evidence,
                profile=profile,
                working=tuple(working),
                agenda=planner.agenda,
                focus_terms=planner.focus_terms,
                limit=request.limit,
            )
        )
        replay = build_replay_record(evidence)
        classification = classify(compiled, replay, evidence.config_diff)
        compiled = attach_classification(compiled, classification, request.tenant_id)
        prompt = ProviderPrompt(
            tenant_id=request.tenant_id,
            messages=(
                ProviderMessage(role="system", content=_ABSTAIN_INSTRUCTIONS),
                ProviderMessage(role="user", content=render_prompt(compiled)),
            ),
        )
        try:
            completion = await asyncio.wait_for(
                self._provider.complete(prompt), self._config.turn_timeout_s
            )
        except (ResiliencyError, AuthFailedError, TimeoutError) as exc:
            return await self._halt(
                request,
                exc,
                completion_tokens=0,
                scope_hints=hints,
                routing_strategy=routing_strategy,
                repo_hints=repo_hints,
            )
        return await self._dispatch(
            request,
            compiled,
            completion,
            planner,
            working,
            scope_hints=hints,
            routing_strategy=routing_strategy,
            repo_hints=repo_hints,
            classification=classification,
        )

    def _finish(
        self,
        request: TurnRequest,
        action: AgentAction,
        done: bool,
        note: str,
        claim: ClaimDraft | None,
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
        classification: ClassificationResult | None = None,
    ) -> TurnResult:
        """Build the terminal result. Logs once, where the context is richest."""
        logger.info(
            "reasoning turn completed tenant_id=%s turn_index=%d action=%s done=%s "
            "strategy=%s hints=%d",
            request.tenant_id,
            request.turn_index,
            action.value,
            done,
            routing_strategy or "-",
            len(scope_hints),
        )
        return TurnResult(
            tenant_id=request.tenant_id,
            investigation_id=request.investigation_id,
            turn_index=request.turn_index,
            action=action,
            done=done,
            note=note,
            claim=claim,
            scope_hints=scope_hints,
            repo_hints=repo_hints,
            routing_strategy=routing_strategy,
            classification=classification,
        )

    async def _halt(
        self,
        request: TurnRequest,
        exc: BaseException,
        completion_tokens: int,
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
    ) -> TurnResult:
        """Record a provider halt. Drafts nothing; the error kind is the note."""
        if isinstance(exc, AuthFailedError):
            kind = "auth_failed"
        elif isinstance(exc, ResiliencyError):
            kind = exc.kind.value
        elif isinstance(exc, TimeoutError):
            kind = FailureKind.TIMEOUT.value
        else:
            kind = FailureKind.UNAVAILABLE.value
        record = TurnRecord(
            tenant_id=request.tenant_id,
            investigation_id=request.investigation_id,
            turn_index=request.turn_index,
            frame_id=request.frame_id,
            frame_version=request.frame_version,
            action=AgentAction.ABSTAIN,
            done=True,
            note=f"provider halted: {kind}",
            error_kind=kind,
            tokens_used=completion_tokens,
            turn_key=f"{request.investigation_id}:{request.turn_index}",
        )
        await self._turns.record(record)
        return self._finish(
            request,
            AgentAction.ABSTAIN,
            True,
            record.note,
            None,
            scope_hints,
            routing_strategy,
            repo_hints,
        )

    async def _dispatch(
        self,
        request: TurnRequest,
        compiled: CompiledContext,
        completion: ProviderCompletion,
        planner: PlannerState,
        working: list[WorkingHypothesis],
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
        classification: ClassificationResult | None = None,
    ) -> TurnResult:
        """Parse one action and execute it. Malformed proposals refuse-and-continue."""
        try:
            raw: object = json.loads(completion.content)
            action_name = raw.get("action") if isinstance(raw, dict) else None
        except (json.JSONDecodeError, ValueError, AttributeError):
            raw, action_name = None, None
        if not isinstance(raw, dict) or not isinstance(action_name, str):
            return await self._record_simple(
                request,
                completion,
                AgentAction.ABSTAIN,
                False,
                "malformed proposal",
                scope_hints,
                routing_strategy,
                repo_hints,
                classification,
            )
        handler = {
            AgentAction.PULL_EVIDENCE.value: self._do_pull,
            AgentAction.WRITE_MEMORY.value: self._do_remember,
            AgentAction.DRAFT_CLAIM.value: self._do_claim,
            AgentAction.ABSTAIN.value: self._do_abstain,
        }.get(action_name)
        if handler is None:
            return await self._record_simple(
                request,
                completion,
                AgentAction.ABSTAIN,
                False,
                "unknown action",
                scope_hints,
                routing_strategy,
                repo_hints,
                classification,
            )
        return await handler(
            request,
            compiled,
            completion,
            planner,
            working,
            raw,
            scope_hints,
            routing_strategy,
            repo_hints,
            classification,
        )

    async def _transcribe(self, request: TurnRequest, completion: ProviderCompletion) -> None:
        """Append the immutable per-turn transcript entry. Never pruned."""
        await self._memory.write(
            MemoryEntry(
                tenant_id=request.tenant_id,
                investigation_id=request.investigation_id,
                key=f"working:turn:{request.turn_index}",
                payload=completion.content[:_TRANSCRIPT_CHARS],
            )
        )

    async def _record_simple(
        self,
        request: TurnRequest,
        completion: ProviderCompletion,
        action: AgentAction,
        done: bool,
        note: str,
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
        classification: ClassificationResult | None = None,
    ) -> TurnResult:
        """Record a turn with no claim. Transcript first, turn row second."""
        await self._transcribe(request, completion)
        record = TurnRecord(
            tenant_id=request.tenant_id,
            investigation_id=request.investigation_id,
            turn_index=request.turn_index,
            frame_id=request.frame_id,
            frame_version=request.frame_version,
            action=action,
            done=done,
            note=note,
            tokens_used=completion.tokens_used,
            turn_key=f"{request.investigation_id}:{request.turn_index}",
            classification=classification,
        )
        await self._turns.record(record)
        return self._finish(
            request,
            action,
            done,
            note,
            None,
            scope_hints,
            routing_strategy,
            repo_hints,
            classification,
        )

    async def _do_abstain(
        self,
        request: TurnRequest,
        compiled: CompiledContext,
        completion: ProviderCompletion,
        planner: PlannerState,
        working: list[WorkingHypothesis],
        raw: dict[str, object],
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
        classification: ClassificationResult | None = None,
    ) -> TurnResult:
        """Abstain with optional done. The only action that can stop the run."""
        _ = (compiled, planner, working)
        done = raw.get("done") is True
        return await self._record_simple(
            request,
            completion,
            AgentAction.ABSTAIN,
            done,
            "abstained",
            scope_hints,
            routing_strategy,
            repo_hints,
            classification,
        )

    async def _do_pull(
        self,
        request: TurnRequest,
        compiled: CompiledContext,
        completion: ProviderCompletion,
        planner: PlannerState,
        working: list[WorkingHypothesis],
        raw: dict[str, object],
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
        classification: ClassificationResult | None = None,
    ) -> TurnResult:
        """Execute an agent-requested pull. Refs join visited; content next turn."""
        _ = (compiled, working)
        try:
            proposal = PullProposal.model_validate(raw)
        except ValueError:
            return await self._record_simple(
                request,
                completion,
                AgentAction.ABSTAIN,
                False,
                "malformed pull",
                scope_hints,
                routing_strategy,
                repo_hints,
                classification,
            )
        if not proposal.query_terms:
            return await self._record_simple(
                request,
                completion,
                AgentAction.ABSTAIN,
                False,
                "empty pull",
                scope_hints,
                routing_strategy,
                repo_hints,
                classification,
            )
        extra = await self._evidence.retrieve(
            EvidenceRequest(
                tenant_id=request.tenant_id,
                query=" ".join(proposal.query_terms),
                limit=request.limit,
            )
        )
        refs = [row.ref for row in extra.entries]
        await self._remember_pulls(request, planner, refs)
        note = (
            f"pulled rows={len(refs)} "
            f"sources={','.join(sorted({row.source.value for row in extra.entries})) or '-'}"
        )
        return await self._record_simple(
            request,
            completion,
            AgentAction.PULL_EVIDENCE,
            False,
            note,
            scope_hints,
            routing_strategy,
            repo_hints,
        )

    async def _do_remember(
        self,
        request: TurnRequest,
        compiled: CompiledContext,
        completion: ProviderCompletion,
        planner: PlannerState,
        working: list[WorkingHypothesis],
        raw: dict[str, object],
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
        classification: ClassificationResult | None = None,
    ) -> TurnResult:
        """Apply a validated memory write. Forbidden keys never reach storage."""
        _ = (compiled, working)
        try:
            proposal = MemoryWriteProposal.model_validate(raw)
        except ValueError:
            return await self._record_simple(
                request,
                completion,
                AgentAction.ABSTAIN,
                False,
                "malformed memory",
                scope_hints,
                routing_strategy,
                repo_hints,
                classification,
            )
        if proposal.region == "planner":
            known = {item.id for item in working}
            dangling = sorted(
                {
                    hypothesis_id
                    for item in proposal.agenda
                    for hypothesis_id in item.for_hypotheses
                    if hypothesis_id not in known
                }
            )
            if dangling:
                return await self._record_simple(
                    request,
                    completion,
                    AgentAction.ABSTAIN,
                    False,
                    f"dangling agenda refs: {','.join(dangling)}",
                    scope_hints,
                    routing_strategy,
                )
            await self._memory.write(
                MemoryEntry(
                    tenant_id=request.tenant_id,
                    investigation_id=request.investigation_id,
                    key=_PLANNER_KEY,
                    payload=PlannerState(
                        agenda=proposal.agenda,
                        focus_terms=proposal.focus_terms,
                        last_turn_summary=proposal.last_turn_summary,
                        visited_refs=planner.visited_refs,
                        provability=dict(planner.provability),
                    )
                    .model_dump_json()
                    .strip(),
                ),
            )
            note = (
                f"remembered region=planner agenda={len(proposal.agenda)} "
                f"focus={len(proposal.focus_terms)}"
            )
        else:
            kept, dropped = self._normalize_working(proposal, request)
            await self._memory.write(
                MemoryEntry(
                    tenant_id=request.tenant_id,
                    investigation_id=request.investigation_id,
                    key=_WORKING_KEY,
                    payload=json.dumps(
                        {
                            "v": 1,
                            "hypotheses": [item.model_dump(mode="json") for item in kept],
                        }
                    ),
                )
            )
            note = f"remembered region=working hypotheses={len(kept)}"
            if dropped:
                note += f" dropped={[item[0] for item in dropped]}"
        return await self._record_simple(
            request,
            completion,
            AgentAction.WRITE_MEMORY,
            False,
            note,
            scope_hints,
            routing_strategy,
            repo_hints,
        )

    def _normalize_working(
        self,
        proposal: MemoryWriteProposal,
        request: TurnRequest,
    ) -> tuple[list[WorkingHypothesis], list[tuple[str, str]]]:
        """Normalize drafts to hypotheses. Unparseable confidence refuses the record."""
        kept: list[WorkingHypothesis] = []
        dropped: list[tuple[str, str]] = []
        for draft in proposal.hypotheses:
            mapped = normalize_confidence(draft.confidence)
            if mapped is None:
                dropped.append((draft.id, draft.confidence))
                continue
            confidence, _ = mapped
            kept.append(
                WorkingHypothesis(
                    id=draft.id,
                    statement=draft.statement,
                    confidence=confidence,
                    confidence_raw=draft.confidence.strip(),
                    citations=draft.citations,
                    status=draft.status,
                    superseded_by=draft.superseded_by,
                    updated_turn=request.turn_index,
                )
            )
        pruned, policy_note = self._enforce_working_ceiling(kept)
        if policy_note:
            dropped.append(("policy", policy_note))
        return pruned, dropped

    def _enforce_working_ceiling(
        self, items: list[WorkingHypothesis]
    ) -> tuple[list[WorkingHypothesis], str]:
        """Deterministic prune under policy priority-v1. Transcript is the backstop."""
        payload = json.dumps([item.model_dump(mode="json") for item in items])
        if len(payload) <= 8192:
            return items, ""
        order = {
            HypothesisStatus.OPEN: 0,
            HypothesisStatus.SUPPORTED: 1,
            HypothesisStatus.SUPERSEDED: 2,
            HypothesisStatus.REFUTED: 3,
        }
        tombstoned = [
            (
                item
                if item.status is not HypothesisStatus.REFUTED
                else item.model_copy(update={"statement": f"tombstone:{item.id}", "citations": ()})
            )
            for item in items
        ]
        ranked = sorted(tombstoned, key=lambda item: (order[item.status], -item.updated_turn))
        kept: list[WorkingHypothesis] = []
        for item in ranked:
            candidate = [*kept, item]
            if len(json.dumps([entry.model_dump(mode="json") for entry in candidate])) > 8192:
                break
            kept.append(item)
        dropped = [item.id for item in ranked if item not in kept]
        return kept, f"priority-v1 dropped={','.join(dropped)}"

    async def _do_claim(
        self,
        request: TurnRequest,
        compiled: CompiledContext,
        completion: ProviderCompletion,
        planner: PlannerState,
        working: list[WorkingHypothesis],
        raw: dict[str, object],
        scope_hints: tuple[ScopeHint, ...] = (),
        routing_strategy: str = "",
        repo_hints: tuple[RepoHint, ...] = (),
        classification: ClassificationResult | None = None,
    ) -> TurnResult:
        """Draft one claim. Citations outside this turn's evidence are dropped, noted."""
        _ = working
        try:
            proposal = ClaimProposal.model_validate(raw)
        except ValueError:
            return await self._record_simple(
                request,
                completion,
                AgentAction.ABSTAIN,
                False,
                "malformed claim",
                scope_hints,
                routing_strategy,
                repo_hints,
                classification,
            )
        allowed = _citable_refs(compiled)
        kept = [cite for cite in proposal.citations if cite.ref in allowed]
        dropped = [cite.ref for cite in proposal.citations if cite.ref not in allowed]
        if proposal.citations and kept:
            provability = "cited" if not dropped else "partial"
        else:
            provability = "uncited"
        draft = ClaimDraft(
            tenant_id=request.tenant_id,
            investigation_id=request.investigation_id,
            statement=proposal.statement,
            citations=tuple(kept),
            orientation_only=proposal.orientation_only,
            provability=ProvabilityStatus(provability),
        )
        await self._claims.save(draft, request.turn_index)
        counts = dict(planner.provability)
        counts[draft.provability.value] = counts.get(draft.provability.value, 0) + 1
        await self._memory.write(
            MemoryEntry(
                tenant_id=request.tenant_id,
                investigation_id=request.investigation_id,
                key=_PLANNER_KEY,
                payload=PlannerState(
                    agenda=planner.agenda,
                    focus_terms=planner.focus_terms,
                    last_turn_summary=planner.last_turn_summary,
                    visited_refs=planner.visited_refs,
                    provability=counts,
                )
                .model_dump_json()
                .strip(),
            )
        )
        note = f"drafted provability={draft.provability.value} citations={len(kept)}"
        if dropped:
            note += f" dropped_refs={','.join(sorted(set(dropped)))}"
        await self._transcribe(request, completion)
        record = TurnRecord(
            tenant_id=request.tenant_id,
            investigation_id=request.investigation_id,
            turn_index=request.turn_index,
            frame_id=request.frame_id,
            frame_version=request.frame_version,
            action=AgentAction.DRAFT_CLAIM,
            done=False,
            note=note,
            tokens_used=completion.tokens_used,
            turn_key=f"{request.investigation_id}:{request.turn_index}",
            classification=classification,
        )
        await self._turns.record(record)
        return self._finish(
            request,
            AgentAction.DRAFT_CLAIM,
            False,
            note,
            draft,
            scope_hints,
            routing_strategy,
            repo_hints,
            classification,
        )

    async def _route_hint(
        self, request: TurnRequest
    ) -> tuple[tuple[ScopeHint, ...], tuple[RepoHint, ...], str]:
        """Step zero: rank repos, resolve to gateway scope. Persists the engine of
        record plus the deterministic control best-effort; an unwritten row never
        halts the turn."""
        if self._router is None:
            return (), (), ""
        logger.debug(
            "routing requested tenant_id=%s frame_id=%s kind=%s references=%d query_chars=%d",
            request.tenant_id,
            request.frame_id,
            request.kind,
            len(request.references),
            len(request.query),
        )
        routed = await self._router.route(
            RoutingRequest(
                tenant_id=request.tenant_id,
                frame_id=request.frame_id,
                kind=request.kind,
                references=request.references,
                query=request.query,
            )
        )
        scope_hints = await self._router.resolve_scope(
            request.tenant_id, routed.hints, await self._live_signals(request.tenant_id)
        )
        logger.debug(
            "routing answered tenant_id=%s frame_id=%s strategy=%s model=%s "
            "repos=%d datasources=%s",
            request.tenant_id,
            request.frame_id,
            routed.strategy,
            routed.model or "-",
            len(routed.hints),
            ",".join(hint.datasource_id for hint in scope_hints) or "-",
        )
        await self._persist_decision(request, routed)
        if self._routing_control is not None:
            control = await self._routing_control.route(
                RoutingRequest(
                    tenant_id=request.tenant_id,
                    frame_id=request.frame_id,
                    kind=request.kind,
                    references=request.references,
                    query=request.query,
                )
            )
            await self._persist_decision(request, control)
        return scope_hints, routed.hints, routed.strategy

    async def _live_signals(self, tenant_id: str) -> Mapping[str, DatasourceRouteSignals] | None:
        """Best-effort liveness for consult ordering. Miss routes unsigned.

        Signals are advisory only: a failed fetch logs with traceback and the
        turn continues exactly as if no port were wired — the hinted==unhinted
        guarantee holds by construction, never by luck.
        """
        if self._signals is None:
            return None
        try:
            return await self._signals.signals_for_tenant(tenant_id)
        except Exception:
            logger.warning(
                "routing signals unreadable tenant_id=%s",
                tenant_id,
                exc_info=True,
            )
            return None

    async def _persist_decision(self, request: TurnRequest, routed: RoutingResult) -> None:
        """Best-effort decision write. Failure is logged with traceback; the turn
        continues blind, and a missing row means unwritten — never silent."""
        if self._routing_decisions is None:
            return
        try:
            await self._routing_decisions.record(
                RoutingDecision(
                    tenant_id=request.tenant_id,
                    investigation_id=request.investigation_id,
                    turn_index=request.turn_index,
                    frame_id=request.frame_id,
                    strategy=routed.strategy,
                    model=routed.model,
                    inventory_digest=routed.inventory_digest,
                    hints=routed.hints,
                    outcome=routed.outcome,
                )
            )
        except Exception:
            logger.warning(
                "routing decision unwritten tenant_id=%s investigation_id=%s turn_index=%d",
                request.tenant_id,
                request.investigation_id,
                request.turn_index,
                exc_info=True,
            )

    async def _load_memory(
        self, request: TurnRequest
    ) -> tuple[PlannerState, list[WorkingHypothesis]]:
        """Load planner snapshot and working set. Corrupt stored state fails fast."""
        planner = PlannerState()
        working: list[WorkingHypothesis] = []
        try:
            for entry in await self._memory.read(request.tenant_id, request.investigation_id):
                if entry.key == _PLANNER_KEY:
                    planner = PlannerState.model_validate(json.loads(entry.payload))
                elif entry.key == _WORKING_KEY:
                    payload = json.loads(entry.payload)
                    working = [
                        WorkingHypothesis.model_validate(item)
                        for item in payload.get("hypotheses", [])
                    ]
        except (ValueError, AttributeError) as exc:
            raise TurnError(f"corrupt stored memory: {exc}") from exc
        return planner, working

    async def _remember_pulls(
        self, request: TurnRequest, planner: PlannerState, refs: list[str]
    ) -> PlannerState:
        """Merge pulled refs into visited marks. Returns the stored snapshot."""
        merged = list(dict.fromkeys([*planner.visited_refs, *refs]))[-_MAX_VISITED_REFS:]
        updated = PlannerState(
            agenda=planner.agenda,
            focus_terms=planner.focus_terms,
            last_turn_summary=planner.last_turn_summary,
            visited_refs=tuple(merged),
            provability=dict(planner.provability),
        )
        await self._memory.write(
            MemoryEntry(
                tenant_id=request.tenant_id,
                investigation_id=request.investigation_id,
                key=_PLANNER_KEY,
                payload=updated.model_dump_json(),
            )
        )
        return updated

    def _pick_profile(self, tenant_id: str) -> TenantProfile:
        """Prefer the default profile; else first by name. Absence is misconfiguration."""
        profiles = self._profiles.list_for_tenant(tenant_id)
        if not profiles:
            raise TurnError(f"no profile for tenant: {tenant_id}")
        for profile in sorted(profiles, key=lambda item: item.name):
            if profile.name == "default":
                selected: TenantProfile = profile
                break
        else:
            selected = sorted(profiles, key=lambda item: item.name)[0]
        return selected


__all__ = [
    "TurnError",
    "TurnLoopService",
    "normalize_confidence",
    "render_prompt",
    "summarize_provability",
]
