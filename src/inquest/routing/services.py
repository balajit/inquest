"""Routing service. Deterministic ranker over a frozen inventory snapshot."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.routing.model import (
    RepoEntry,
    RepoInventoryPort,
    RoutingRequest,
    RoutingResult,
)
from inquest.routing.rank import rank_services

logger = get_logger(__name__)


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


class RepoGuidingAgent:
    """Rank starting services. Same frame plus same inventory, same ranking."""

    def __init__(self, inventory: RepoInventoryPort) -> None:
        self._inventory = inventory

    @traced("routing.route")
    @timed("routing.route")
    async def route(self, request: RoutingRequest) -> RoutingResult:
        """Fetch the snapshot, rank it, log the outcome. Empty store routes blind."""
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
        result = rank_services(request, entries)
        top = result.hints[0].datasource_id if result.hints else "-"
        logger.info(
            "routing completed tenant_id=%s frame_id=%s hints=%d top=%s digest=%s",
            request.tenant_id,
            request.frame_id,
            len(result.hints),
            top,
            digest,
        )
        return result


def build_repo_guiding_agent(inventory: RepoInventoryPort) -> RepoGuidingAgent:
    """Build the ranker over a port. Static file today, live source tomorrow."""
    agent = RepoGuidingAgent(inventory)
    logger.info("repo guiding agent built")
    return agent


__all__ = ["RepoGuidingAgent", "build_repo_guiding_agent", "inventory_digest"]
