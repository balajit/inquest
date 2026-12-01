"""Routing service. Deterministic ranker plus optional LLM judge over one snapshot."""

from __future__ import annotations

import hashlib
import json
import logging
from asyncio import Semaphore, gather, wait_for
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from inquest.code_intel.tables import TableActivity
from inquest.foundation.llm.core.model import (
    ChatMessage,
    ChatRole,
    CompletionRequest,
)
from inquest.foundation.llm.interface import LlmCompletionPort
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import ResiliencyError
from inquest.foundation.telemetry import timed, traced
from inquest.registry.model import RepositoryDetails
from inquest.routing.cache import RouteMapCachePort
from inquest.routing.context_version import build_context_version, validate_route_map
from inquest.routing.evidence import (
    TableEvidence,
    TableEvidencePort,
    evidence_for_table,
    evidence_from_snapshot,
)
from inquest.routing.model import (
    DatasourceRouteSignals,
    DatasourceSignalsPort,
    LiveDataRead,
    LiveDataStatus,
    RepoEntry,
    RepoHint,
    RepoInventoryPort,
    RoutingOutcome,
    RoutingRequest,
    RoutingResult,
    ScopeHint,
)
from inquest.routing.prompt import SUBMIT_TOOL, render_routing_prompt
from inquest.routing.rank import rank_services
from inquest.routing.signals import SnapshotRowReader
from inquest.routing.tools import graph_tool_names, run_graph_tool
from inquest.routing.tools import routing_tools as full_routing_tools
from inquest.runtime.db import StoredCatalog
from inquest.runtime.signals import activity_from_snapshot

logger = get_logger(__name__)

_MAX_HINTS = 3
"""Top-N cap. The agent suggests starting points, never the whole estate."""

_MAX_TURNS = 5
"""Hard turn cap. Three is the success target; five never exceeded."""

_SUBMIT_NAME = "submit_repo_ranking"
"""Terminal tool. Graph reads never substitute for an answer."""


def inventory_digest(inventory: Sequence[RepoEntry]) -> str:
    """Content hash of the snapshot. Stale inventories show up, never silently.

    Aliases are deprecated and excluded: alias edits never move the digest.
    """
    canonical = json.dumps(
        [
            {
                "repo_root": entry.repo_root,
                "kind": entry.kind,
                "service_names": sorted(entry.service_names),
                "provides": sorted(entry.provides),
                "datasource_ids": sorted(entry.datasource_ids),
                "owns": sorted(entry.owns),
                "exposed_paths": sorted(entry.exposed_paths),
                "summary": entry.summary,
                "responsibilities": entry.responsibilities,
                "workflows": entry.workflows,
            }
            for entry in inventory
        ],
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _parse_hints(payload: str, entries: tuple[RepoEntry, ...]) -> list[RepoHint] | None:
    """Parse one model answer into validated repo hints. None means unparseable."""
    try:
        raw: object = json.loads(payload)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(raw, list):
        return None
    known = {entry.repo_root for entry in entries}
    hints: list[RepoHint] = []
    if len(raw) > _MAX_HINTS:
        return None
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        repo_root = item.get("repo_root")
        reason = item.get("reason")
        if not isinstance(repo_root, str) or not repo_root.strip():
            return None
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
            return None
        if repo_root in seen:
            return None
        seen.add(repo_root)
        if repo_root not in known:
            logger.warning("routing dropped unknown repo_root=%s", repo_root[:64])
            continue
        hints.append(
            RepoHint(
                repo_root=repo_root,
                rank=len(hints) + 1,
                reason=reason,
            )
        )
    return hints if hints or not raw else None


def _parse_tool_calls(
    calls: tuple[object, ...], entries: tuple[RepoEntry, ...]
) -> list[RepoHint] | None:
    """Parse one submit_repo_ranking call into validated hints. None means unparseable."""
    if not calls:
        return None
    if len(calls) != 1:
        return None
    first = calls[0]
    name = getattr(first, "name", "")
    if name != "submit_repo_ranking":
        return None
    try:
        raw: object = json.loads(getattr(first, "arguments", "") or "{}")
    except (json.JSONDecodeError, ValueError):
        return None
    items = raw.get("hints") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return None
    known = {entry.repo_root for entry in entries}
    hints: list[RepoHint] = []
    if len(items) > _MAX_HINTS:
        return None
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            return None
        repo_root = item.get("repo_root")
        reason = item.get("reason")
        if not isinstance(repo_root, str) or not repo_root.strip():
            return None
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
            return None
        if repo_root in seen:
            return None
        seen.add(repo_root)
        if repo_root not in known:
            logger.warning("routing dropped unknown repo_root=%s", repo_root[:64])
            continue
        hints.append(
            RepoHint(
                repo_root=repo_root,
                rank=len(hints) + 1,
                reason=reason,
            )
        )
    return hints if hints or not items else None


def _tool_result_signals(result_text: str) -> tuple[set[str], set[str]]:
    """Repos plus edges named in one tool result. Drives the early-stop check."""
    try:
        payload: object = json.loads(result_text)
    except (json.JSONDecodeError, ValueError):
        return set(), set()
    repos: set[str] = set()
    edges: set[str] = set()

    def _walk(node: object) -> None:
        if isinstance(node, dict):
            repo = node.get("repo_root")
            if isinstance(repo, str) and repo:
                repos.add(repo)
            service = node.get("service")
            if isinstance(service, str) and service:
                repos.add(service)
            peer = node.get("peer")
            if isinstance(peer, str) and peer:
                repos.add(peer)
            consumer = node.get("consumer")
            provider = node.get("provider")
            if isinstance(consumer, str) and isinstance(provider, str):
                edges.add(f"{consumer}->{provider}")
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for value in node:
                _walk(value)

    _walk(payload)
    return repos, edges


class RepoGuidingAgent:
    """Rank starting services. Deterministic core, optional LLM judge on top."""

    def __init__(
        self,
        inventory: RepoInventoryPort,
        llm: LlmCompletionPort | None = None,
        *,
        route_map_cache: RouteMapCachePort | None = None,
        registry_details: tuple[RepositoryDetails, ...] = (),
        provider: str = "",
        signals: DatasourceSignalsPort | None = None,
        snapshots: SnapshotRowReader | None = None,
        evidence: TableEvidencePort | None = None,
        timeout_s: float = 30.0,
        max_live_reads: int = 8,
    ) -> None:
        self._inventory = inventory
        self._llm = llm
        self._route_map_cache = route_map_cache
        self._registry_details = registry_details
        self._provider = provider
        self._signals = signals
        self._snapshots = snapshots
        self._evidence = evidence
        self._timeout_s = timeout_s
        self._live_semaphore = Semaphore(max_live_reads)

    async def _live_tool_data(
        self, tenant_id: str, entries: tuple[RepoEntry, ...]
    ) -> tuple[
        Mapping[str, DatasourceRouteSignals],
        dict[str, dict[str, TableActivity]],
        dict[str, dict[str, TableEvidence]],
        Mapping[str, LiveDataRead],
    ]:
        """Best-effort liveness for the hot tools. Misses read unavailable.

        Signals come from the agent-side port; per-table activity comes from
        snapshot windows for the datasources the inventory names. Evidence
        joins the same snapshot plus the ledger where a reader is present,
        snapshot-only otherwise. Either miss degrades the hot tools to
        explicit errors, never silent empties.
        """
        signals: Mapping[str, DatasourceRouteSignals] = {}
        signal_status = LiveDataRead(
            status="not_configured" if self._signals is None else "available_empty"
        )
        if self._signals is not None:
            try:
                signals = await self._signals.signals_for_tenant(tenant_id)
                signal_status = LiveDataRead(
                    status="available_with_data" if signals else "available_empty"
                )
            except Exception:
                logger.exception("routing signals fault tenant_id=%s", tenant_id)
                signals = {}
                signal_status = LiveDataRead(status="unavailable")
        activity: dict[str, dict[str, TableActivity]] = {}
        table_evidence: dict[str, dict[str, TableEvidence]] = {}
        availability: dict[str, LiveDataRead] = {"signals": signal_status}
        if self._snapshots is not None or self._evidence is not None:

            async def read_datasource(
                datasource_id: str,
            ) -> tuple[
                str,
                StoredCatalog | None,
                Mapping[str, TableEvidence] | None,
                dict[str, LiveDataRead],
            ]:
                async with self._live_semaphore:
                    snapshot: StoredCatalog | None = None
                    snapshot_status = LiveDataRead(
                        status=("not_configured" if self._snapshots is None else "unavailable"),
                        provenance="snapshot",
                    )
                    if self._snapshots is not None:
                        try:
                            snapshot = await self._snapshots.aget(tenant_id, datasource_id)
                            age_seconds = (
                                max(
                                    0,
                                    int(
                                        (datetime.now(UTC) - snapshot.reflected_at).total_seconds()
                                    ),
                                )
                                if snapshot is not None
                                else None
                            )
                            snapshot_status = LiveDataRead(
                                status=(
                                    "available_with_data"
                                    if snapshot is not None and snapshot.tables
                                    else "available_empty"
                                ),
                                provenance="snapshot",
                                age_seconds=age_seconds,
                            )
                        except Exception:
                            logger.exception(
                                "routing snapshot fault tenant_id=%s datasource_id=%s",
                                tenant_id,
                                datasource_id,
                            )
                    evidence_value: Mapping[str, TableEvidence] | None = None
                    evidence_partial = False
                    evidence_status = LiveDataRead(
                        status=("not_configured" if self._evidence is None else "unavailable"),
                        provenance="evidence",
                    )
                    if self._evidence is not None:
                        try:
                            evidence_read = await self._evidence.evidence_for(
                                tenant_id, datasource_id
                            )
                            evidence_partial = evidence_read.partial
                            # A missing/faulted snapshot inside the port is never
                            # represented as a successful empty read here: only a
                            # present snapshot (with or without rows) makes the
                            # joined rows a usable evidence_value.
                            evidence_value = (
                                dict(evidence_read.rows)
                                if evidence_read.snapshot.status != "unavailable"
                                else None
                            )
                            if evidence_partial:
                                evidence_status = LiveDataRead(
                                    status="partial",
                                    provenance="evidence",
                                    detail=(
                                        f"ledger={evidence_read.ledger.status}"
                                        f":{evidence_read.ledger.detail}"
                                    )[:128],
                                )
                            elif evidence_read.snapshot.status == "unavailable":
                                evidence_status = LiveDataRead(
                                    status="unavailable",
                                    provenance="evidence",
                                    detail=evidence_read.snapshot.detail,
                                )
                            elif evidence_value:
                                evidence_status = LiveDataRead(
                                    status="available_with_data", provenance="evidence"
                                )
                            else:
                                evidence_status = LiveDataRead(
                                    status="available_empty", provenance="evidence"
                                )
                        except Exception:
                            logger.exception(
                                "routing evidence fault tenant_id=%s datasource_id=%s",
                                tenant_id,
                                datasource_id,
                            )
                    if (
                        snapshot_status.status == "unavailable"
                        or evidence_status.status == "unavailable"
                    ) and not (evidence_value is None and snapshot is not None and snapshot.tables):
                        aggregate = LiveDataRead(
                            status=(
                                "fallback-stale"
                                if (
                                    evidence_value is None
                                    and snapshot is not None
                                    and snapshot.tables
                                )
                                else "unavailable"
                            ),
                            detail=(
                                f"source=snapshot age_s={snapshot_status.age_seconds or 0}"
                                if evidence_value is None
                                and snapshot is not None
                                and snapshot.tables
                                else "one or more live sources unavailable"
                            ),
                            provenance=(
                                "snapshot-fallback"
                                if evidence_value is None
                                and snapshot is not None
                                and snapshot.tables
                                else ""
                            ),
                            age_seconds=(
                                snapshot_status.age_seconds
                                if evidence_value is None
                                and snapshot is not None
                                and snapshot.tables
                                else None
                            ),
                        )
                    elif evidence_value is None and snapshot is not None:
                        aggregate = LiveDataRead(
                            status=("fallback-stale" if snapshot.tables else "unavailable"),
                            detail=(
                                f"source=snapshot age_s={snapshot_status.age_seconds or 0}"
                                if snapshot.tables
                                else "snapshot empty; evidence unavailable"
                            ),
                            provenance="snapshot-fallback" if snapshot.tables else "",
                            age_seconds=snapshot_status.age_seconds if snapshot.tables else None,
                        )
                    elif evidence_value is None:
                        aggregate = LiveDataRead(status="unavailable")
                    elif evidence_partial:
                        aggregate = LiveDataRead(
                            status="partial", provenance="evidence", detail=evidence_status.detail
                        )
                    elif evidence_value:
                        aggregate = LiveDataRead(status="available_with_data")
                    else:
                        aggregate = LiveDataRead(status="available_empty")
                    return (
                        datasource_id,
                        snapshot,
                        evidence_value,
                        {
                            "aggregate": aggregate,
                            "snapshot": snapshot_status,
                            "evidence": evidence_status,
                        },
                    )

            reads = await gather(
                *(
                    read_datasource(datasource_id)
                    for datasource_id in sorted(
                        {datasource for entry in entries for datasource in entry.datasource_ids}
                    )
                )
            )
            for datasource_id, snapshot, evidence_value, read_status in reads:
                for source, status in read_status.items():
                    availability[f"{datasource_id}:{source}"] = status
                availability[datasource_id] = read_status["aggregate"]
                if snapshot is not None:
                    activity[datasource_id] = activity_from_snapshot(snapshot)
                if evidence_value is not None:
                    table_evidence[datasource_id] = dict(evidence_value)
                elif snapshot is not None:
                    table_evidence[datasource_id] = evidence_from_snapshot(snapshot)
        return signals, activity, table_evidence, availability

    @traced("routing.route")
    @timed("routing.route")
    async def route(self, request: RoutingRequest) -> RoutingResult:
        """Fetch, judge, and return a bounded routing result."""
        try:
            return await wait_for(self._route(request), timeout=self._timeout_s)
        except TimeoutError:
            logger.warning(
                "routing deadline expired tenant_id=%s frame_id=%s",
                request.tenant_id,
                request.frame_id,
                exc_info=True,
            )
            return RoutingResult(
                tenant_id=request.tenant_id,
                strategy="llm" if self._llm is not None else "deterministic",
                outcome="budget_exhausted",
            )

    async def _route(self, request: RoutingRequest) -> RoutingResult:
        """Implementation behind the end-to-end deadline."""
        entries = await self._inventory.list_repos(request.tenant_id)
        digest = inventory_digest(entries)
        logger.debug(
            "routing requested tenant_id=%s frame_id=%s kind=%s refs=%d inventory=%d digest=%s",
            request.tenant_id,
            request.frame_id,
            request.kind,
            len(request.references),
            len(entries),
            digest,
        )
        logger.debug("routing tools offered count=%d", len(full_routing_tools()))
        if self._llm is None or not entries:
            return await self._route_deterministic(request, entries, digest, reason="no-llm")
        if self._provider.strip().casefold() == "google":
            logger.warning(
                "routing provider google has no tool parity tenant_id=%s frame_id=%s",
                request.tenant_id,
                request.frame_id,
            )
            return RoutingResult(
                tenant_id=request.tenant_id,
                hints=(),
                strategy="llm",
                inventory_digest=digest,
                outcome="unsupported_provider",
            )
        route_map_status: LiveDataStatus = (
            "not_configured" if self._route_map_cache is None else "unavailable"
        )
        route_map = None
        if self._route_map_cache is not None:
            try:
                route_map = await self._route_map_cache.get(request.tenant_id)
            except Exception:
                logger.exception(
                    "routing cache fault tenant_id=%s frame_id=%s",
                    request.tenant_id,
                    request.frame_id,
                )
                route_map = None
        context_version = build_context_version(request.tenant_id, digest, self._registry_details)
        route_map, route_map_read = validate_route_map(context_version, route_map)
        if route_map is None and route_map_read.status != "unavailable":
            # Rejected for cause (tenant/digest mismatch), not simple absence.
            route_map_status = route_map_read.status
        route_map_digest = route_map.digest if route_map is not None else ""
        if route_map_digest:
            # Make the pinned object's own claim literally true: route_map_digest
            # is populated on this model_copy, not left at build_context_version's
            # empty default. frozen=True means this is a new instance, never a
            # mutation of the original pin.
            context_version = context_version.model_copy(
                update={"route_map_digest": route_map_digest}
            )
        logger.info(
            "route-map validated tenant_id=%s frame_id=%s status=%s detail=%s "
            "route_map_digest=%s inventory_digest=%s source_revisions=%d",
            request.tenant_id,
            request.frame_id,
            route_map_read.status,
            route_map_read.detail,
            route_map_digest,
            context_version.inventory_digest,
            len(context_version.source_revisions),
        )
        tool_signals, tool_activity, tool_evidence, tool_availability = await self._live_tool_data(
            request.tenant_id, entries
        )
        tool_availability = {**tool_availability, "route_map": route_map_read}
        try:
            system, user = render_routing_prompt(
                request, entries, tool_evidence or None, tool_availability
            )
        except Exception:
            logger.exception(
                "routing fault tenant_id=%s frame_id=%s", request.tenant_id, request.frame_id
            )
            raise
        messages: list[ChatMessage] = [system, user]
        seen_calls: set[str] = set()
        seen_repos: set[str] = set()
        seen_edges: set[str] = set()
        graph_allowed = True
        model_name = ""
        graph_names = set(graph_tool_names())
        for turn in range(_MAX_TURNS):
            tools = full_routing_tools() if graph_allowed else (SUBMIT_TOOL,)
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "routing llm request tenant_id=%s frame_id=%s turn=%d tools=%d messages=%d",
                    request.tenant_id,
                    request.frame_id,
                    turn,
                    len(tools),
                    len(messages),
                )
            try:
                completion = await self._llm.complete(
                    CompletionRequest(messages=tuple(messages), tools=tools, tool_choice="required")
                )
            except ResiliencyError:
                raise
            except Exception:
                logger.exception(
                    "routing fault tenant_id=%s frame_id=%s",
                    request.tenant_id,
                    request.frame_id,
                )
                raise
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "routing llm response tenant_id=%s frame_id=%s turn=%d "
                    "text_chars=%d tool_calls=%d",
                    request.tenant_id,
                    request.frame_id,
                    turn,
                    len(completion.text),
                    len(completion.tool_calls),
                )
            model_name = completion.model or model_name
            if not completion.tool_calls:
                hints = _parse_hints(completion.text, entries)
                return self._finish_text(
                    request, entries, digest, model_name, hints, route_map_digest
                )
            first = completion.tool_calls[0]
            if first.name == _SUBMIT_NAME:
                hints = _parse_tool_calls(completion.tool_calls, entries)
                if hints is None:
                    return self._finish_unparseable(request, digest, model_name, route_map_digest)
                return self._finish_hints(
                    request, digest, model_name, hints, route_map_digest=route_map_digest
                )
            if any(call.name not in graph_names for call in completion.tool_calls):
                logger.warning(
                    "routing unknown tool tenant_id=%s frame_id=%s tool=%s",
                    request.tenant_id,
                    request.frame_id,
                    first.name[:64],
                )
                return self._finish_unparseable(request, digest, model_name, route_map_digest)
            if any(
                f"{call.name}\n{call.arguments}" in seen_calls for call in completion.tool_calls
            ):
                logger.warning(
                    "routing repeated tool call tenant_id=%s frame_id=%s tool=%s",
                    request.tenant_id,
                    request.frame_id,
                    first.name,
                )
                graph_allowed = False
                messages.append(
                    ChatMessage(
                        role=ChatRole.ASSISTANT,
                        content=completion.text or f"calling {first.name}",
                        tool_calls=completion.tool_calls,
                    )
                )
                for call in completion.tool_calls:
                    messages.append(
                        ChatMessage(
                            role=ChatRole.TOOL,
                            content='{"error": "repeated call; submit ranking now"}',
                            call_id=call.call_id,
                        )
                    )
                continue
            for call in completion.tool_calls:
                seen_calls.add(f"{call.name}\n{call.arguments}")
            try:
                results = [
                    run_graph_tool(
                        call.name,
                        call.arguments,
                        entries,
                        route_map,
                        self._registry_details,
                        signals=tool_signals,
                        activity=tool_activity,
                        evidence=tool_evidence or None,
                        availability=tool_availability,
                        route_map_status=route_map_status,
                    )
                    for call in completion.tool_calls
                ]
            except Exception:
                logger.exception(
                    "routing fault tenant_id=%s frame_id=%s",
                    request.tenant_id,
                    request.frame_id,
                )
                raise
            turn_repos: set[str] = set()
            turn_edges: set[str] = set()
            for result_text in results:
                repos, edges = _tool_result_signals(result_text)
                turn_repos |= repos
                turn_edges |= edges
            result_digest = hashlib.sha256("\n".join(results).encode("utf-8")).hexdigest()
            if result_digest in seen_calls:
                logger.warning(
                    "routing no new signals tenant_id=%s frame_id=%s tool=%s",
                    request.tenant_id,
                    request.frame_id,
                    first.name,
                )
                graph_allowed = False
            seen_repos |= turn_repos
            seen_edges |= turn_edges
            seen_calls.add(result_digest)
            messages.append(
                ChatMessage(
                    role=ChatRole.ASSISTANT,
                    content=completion.text or f"calling {first.name}",
                    tool_calls=completion.tool_calls,
                )
            )
            for call, result_text in zip(completion.tool_calls, results, strict=True):
                messages.append(
                    ChatMessage(
                        role=ChatRole.TOOL,
                        content=result_text or "{}",
                        call_id=call.call_id,
                    )
                )
        logger.warning(
            "routing budget expired tenant_id=%s frame_id=%s",
            request.tenant_id,
            request.frame_id,
        )
        logger.info(
            "routing completed tenant_id=%s frame_id=%s hints=0 top=- digest=%s strategy=llm",
            request.tenant_id,
            request.frame_id,
            digest,
        )
        return RoutingResult(
            tenant_id=request.tenant_id,
            hints=(),
            strategy="llm",
            model=model_name,
            inventory_digest=digest,
            route_map_digest=route_map_digest,
            outcome="budget_exhausted",
        )

    def _finish_hints(
        self,
        request: RoutingRequest,
        digest: str,
        model_name: str,
        hints: list[RepoHint],
        outcome: RoutingOutcome | None = None,
        route_map_digest: str = "",
    ) -> RoutingResult:
        """Terminal submit path: validated hints, one INFO landmark."""
        top = hints[0].repo_root if hints else "-"
        logger.info(
            "routing completed tenant_id=%s frame_id=%s hints=%d top=%s digest=%s strategy=llm",
            request.tenant_id,
            request.frame_id,
            len(hints),
            top,
            digest,
        )
        return RoutingResult(
            tenant_id=request.tenant_id,
            hints=tuple(hints),
            strategy="llm",
            model=model_name,
            inventory_digest=digest,
            route_map_digest=route_map_digest,
            outcome=outcome or ("ranked" if hints else "no_match"),
        )

    def _finish_unparseable(
        self,
        request: RoutingRequest,
        digest: str,
        model_name: str,
        route_map_digest: str = "",
    ) -> RoutingResult:
        """Unparseable model answer: empty hints with a warning, never a guess."""
        logger.warning(
            "routing unparseable tenant_id=%s frame_id=%s",
            request.tenant_id,
            request.frame_id,
        )
        logger.info(
            "routing completed tenant_id=%s frame_id=%s hints=0 top=- digest=%s strategy=llm",
            request.tenant_id,
            request.frame_id,
            digest,
        )
        return RoutingResult(
            tenant_id=request.tenant_id,
            hints=(),
            strategy="llm",
            model=model_name,
            inventory_digest=digest,
            route_map_digest=route_map_digest,
            outcome="unparseable",
        )

    def _finish_text(
        self,
        request: RoutingRequest,
        entries: tuple[RepoEntry, ...],
        digest: str,
        model_name: str,
        hints: list[RepoHint] | None,
        route_map_digest: str = "",
    ) -> RoutingResult:
        """Text-only answer path: validated hints or empty on unparseable."""
        if hints is None:
            return self._finish_unparseable(request, digest, model_name, route_map_digest)
        return self._finish_hints(
            request, digest, model_name, hints, route_map_digest=route_map_digest
        )

    async def _route_deterministic(
        self,
        request: RoutingRequest,
        entries: tuple[RepoEntry, ...],
        digest: str,
        reason: str,
        evidence: Mapping[str, Mapping[str, TableEvidence]] | None = None,
    ) -> RoutingResult:
        """Deterministic fallback and no-LLM path. Always available, always auditable."""
        availability: Mapping[str, LiveDataRead] = {}
        if evidence is None:
            _, _, live_evidence, availability = await self._live_tool_data(
                request.tenant_id, entries
            )
            evidence = live_evidence or None
        result = rank_services(request, entries, evidence)
        unavailable = False
        if availability:
            unavailable = any(item.status == "unavailable" for item in availability.values())
        top = result.hints[0].repo_root if result.hints else "-"
        logger.info(
            "routing completed tenant_id=%s frame_id=%s hints=%d top=%s digest=%s "
            "strategy=deterministic reason=%s",
            request.tenant_id,
            request.frame_id,
            len(result.hints),
            top,
            digest,
            reason,
        )
        return RoutingResult(
            tenant_id=result.tenant_id,
            hints=result.hints,
            strategy="deterministic",
            inventory_digest=digest,
            outcome="ranked" if result.hints else ("unavailable" if unavailable else "no_match"),
        )

    async def resolve_scope(
        self,
        tenant_id: str,
        hints: tuple[RepoHint, ...],
        signals: Mapping[str, DatasourceRouteSignals] | None = None,
        evidence: Mapping[str, Mapping[str, TableEvidence]] | None = None,
    ) -> tuple[ScopeHint, ...]:
        """Resolve repo hints to gateway datasource hints.

        Order follows repo rank; live signals reorder consult priority without
        narrowing: verified datasources lead, hot breaks ties within equal
        standing, and every hinted datasource stays in the list. Reasons carry
        the firing signals so the agent can explain the order. Evidence adds
        meta tokens (rows, counts-guarded, refused) without narrowing.
        """
        if not hints:
            return ()
        entries = await self._inventory.list_repos(tenant_id)
        by_root = {entry.repo_root: entry for entry in entries}
        known: dict[str, DatasourceRouteSignals] = dict(signals or {})
        ordered: list[tuple[tuple[int, int, int, str], ScopeHint]] = []
        for position, hint in enumerate(hints):
            entry = by_root.get(hint.repo_root)
            if entry is None:
                logger.warning("routing dropped unknown repo_root=%s", hint.repo_root[:64])
                continue
            for datasource_id in sorted(set(entry.datasource_ids)):
                signal = known.get(datasource_id, DatasourceRouteSignals())
                reasons = [hint.reason]
                if signal.verified:
                    reasons.append("verified")
                if signal.hot:
                    reasons.append("hot")
                table_map = evidence.get(datasource_id) if evidence else None
                if table_map and entry.owns:
                    hits = 0
                    guarded = False
                    refused = False
                    for noun in entry.owns:
                        head = noun.split(":", 1)[0].strip()
                        if not head:
                            continue
                        if "." in head:
                            schema, _, table = head.partition(".")
                            found = evidence_for_table(
                                table_map, schema.strip() or None, table.strip()
                            )
                        else:
                            found = evidence_for_table(table_map, None, head)
                        if found is None:
                            continue
                        if found.outcome == "refused":
                            refused = True
                        elif found.outcome in ("guarded", "timeout"):
                            guarded = True
                        elif found.row_count is not None and found.row_count > 0:
                            hits += 1
                    if hits:
                        reasons.append("rows")
                    if guarded:
                        reasons.append("counts-guarded")
                    if refused:
                        reasons.append("refused")
                ordered.append(
                    (
                        (
                            0 if signal.verified else 1,
                            position,
                            0 if signal.hot else 1,
                            datasource_id,
                        ),
                        ScopeHint(
                            datasource_id=datasource_id,
                            rank=hint.rank,
                            reason=" ".join(reasons),
                        ),
                    )
                )
        ordered.sort(key=lambda item: item[0])
        # Rank is list position: the gateway consults in rank order, so the
        # emitted rank must describe the final order, not the repo rank.
        return tuple(
            hint.model_copy(update={"rank": position + 1})
            for position, (_, hint) in enumerate(ordered)
        )


def build_repo_guiding_agent(
    inventory: RepoInventoryPort,
    llm: LlmCompletionPort | None = None,
    *,
    route_map_cache: RouteMapCachePort | None = None,
    registry_details: tuple[RepositoryDetails, ...] = (),
    provider: str = "",
    signals: DatasourceSignalsPort | None = None,
    snapshots: SnapshotRowReader | None = None,
    evidence: TableEvidencePort | None = None,
) -> RepoGuidingAgent:
    """Build the router over an inventory port, with an optional LLM judge."""
    agent = RepoGuidingAgent(
        inventory,
        llm,
        route_map_cache=route_map_cache,
        registry_details=registry_details,
        provider=provider,
        signals=signals,
        snapshots=snapshots,
        evidence=evidence,
    )
    logger.info("repo guiding agent built llm=%s", "on" if llm is not None else "off")
    return agent


__all__ = ["RepoGuidingAgent", "build_repo_guiding_agent", "inventory_digest"]
