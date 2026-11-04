"""Routing service. Deterministic ranker plus optional LLM judge over one snapshot."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from inquest.foundation.llm.core.model import CompletionRequest
from inquest.foundation.llm.interface import LlmCompletionPort
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import ResiliencyError
from inquest.foundation.telemetry import timed, traced
from inquest.routing.model import (
    RepoEntry,
    RepoInventoryPort,
    RoutingRequest,
    RoutingResult,
    ScopeHint,
)
from inquest.routing.prompt import render_routing_prompt
from inquest.routing.rank import rank_services

logger = get_logger(__name__)

_MAX_HINTS = 3
"""Top-N cap. The agent suggests starting points, never the whole estate."""


def inventory_digest(inventory: Sequence[RepoEntry]) -> str:
    """Content hash of the snapshot. Stale inventories show up, never silently."""
    canonical = json.dumps(
        [
            {
                "repo_root": entry.repo_root,
                "service_names": sorted(entry.service_names),
                "datasource_ids": sorted(entry.datasource_ids),
                "owns": sorted(entry.owns),
            }
            for entry in inventory
        ],
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _parse_hints(payload: str, entries: tuple[RepoEntry, ...]) -> list[ScopeHint] | None:
    """Parse one model answer into validated hints. None means unparseable."""
    try:
        raw: object = json.loads(payload)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(raw, list):
        return None
    known = {datasource for entry in entries for datasource in entry.datasource_ids}
    hints: list[ScopeHint] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        datasource = item.get("datasource_id")
        reason = item.get("reason", "")
        if not isinstance(datasource, str) or not datasource:
            return None
        if datasource not in known:
            logger.warning("routing dropped unknown datasource_id=%s", datasource[:64])
            continue
        hints.append(
            ScopeHint(
                datasource_id=datasource,
                rank=len(hints) + 1,
                reason=str(reason)[:200] if isinstance(reason, str) else "",
            )
        )
        if len(hints) >= _MAX_HINTS:
            break
    return hints


class RepoGuidingAgent:
    """Rank starting services. Deterministic core, optional LLM judge on top."""

    def __init__(self, inventory: RepoInventoryPort, llm: LlmCompletionPort | None = None) -> None:
        self._inventory = inventory
        self._llm = llm

    @traced("routing.route")
    @timed("routing.route")
    async def route(self, request: RoutingRequest) -> RoutingResult:
        """Fetch the snapshot, judge it, log the outcome. Empty store routes blind."""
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
        if self._llm is None or not entries:
            return await self._route_deterministic(request, entries, digest, reason="no-llm")
        try:
            system, user = render_routing_prompt(request, entries)
            completion = await self._llm.complete(CompletionRequest(messages=(system, user)))
        except ResiliencyError:
            raise
        except Exception:
            logger.exception(
                "routing fault tenant_id=%s frame_id=%s", request.tenant_id, request.frame_id
            )
            raise
        hints = _parse_hints(completion.text, entries)
        if hints is None:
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
                model=completion.model or "",
                inventory_digest=digest,
            )
        top = hints[0].datasource_id if hints else "-"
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
            model=completion.model or "",
            inventory_digest=digest,
        )

    async def _route_deterministic(
        self, request: RoutingRequest, entries: tuple[RepoEntry, ...], digest: str, reason: str
    ) -> RoutingResult:
        """Deterministic fallback and no-LLM path. Always available, always auditable."""
        result = rank_services(request, entries)
        top = result.hints[0].datasource_id if result.hints else "-"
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
        )


def build_repo_guiding_agent(
    inventory: RepoInventoryPort, llm: LlmCompletionPort | None = None
) -> RepoGuidingAgent:
    """Build the router over an inventory port, with an optional LLM judge."""
    agent = RepoGuidingAgent(inventory, llm)
    logger.info("repo guiding agent built llm=%s", "on" if llm is not None else "off")
    return agent


__all__ = ["RepoGuidingAgent", "build_repo_guiding_agent", "inventory_digest"]
