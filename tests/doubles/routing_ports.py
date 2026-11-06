"""Routing port fakes for consumer tests. Deterministic, no I/O."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from inquest.routing.model import (
    RepoEntry,
    RepoGuidingAgentPort,
    RepoHint,
    RepoInventoryError,
    RepoInventoryPort,
    RoutingRequest,
    RoutingResult,
    ScopeHint,
)


class ScriptedRepoGuidingAgent:
    """Guiding port fake keyed by frame. Records requests, replays canned hints."""

    def __init__(
        self,
        *hints: RepoHint,
        strategy: str = "deterministic",
        inventory: tuple[RepoEntry, ...] = (),
    ) -> None:
        self._hints = hints
        self._strategy = strategy
        self._inventory = inventory
        self.calls: list[RoutingRequest] = []

    async def route(self, request: RoutingRequest) -> RoutingResult:
        """Record one request. Same hints every call."""
        self.calls.append(request)
        return RoutingResult(
            tenant_id=request.tenant_id,
            hints=self._hints,
            strategy=self._strategy,  # type: ignore[arg-type]
        )

    async def resolve_scope(
        self, tenant_id: str, hints: tuple[RepoHint, ...]
    ) -> tuple[ScopeHint, ...]:
        """Resolve canned repo hints through the canned inventory."""
        _ = tenant_id
        by_root = {entry.repo_root: entry for entry in self._inventory}
        resolved: list[ScopeHint] = []
        for hint in hints or self._hints:
            entry = by_root.get(hint.repo_root)
            if entry is None:
                continue
            for datasource_id in sorted(set(entry.datasource_ids)):
                resolved.append(
                    ScopeHint(
                        datasource_id=datasource_id,
                        rank=hint.rank,
                        reason=hint.reason,
                    )
                )
        return tuple(resolved)


def assert_repo_guiding_port_contract(make: Callable[[], RepoGuidingAgentPort]) -> None:
    """Shared routing shape: ranked hints, deterministic replay, port holds."""

    def _request(**overrides: object) -> RoutingRequest:
        fields: dict[str, object] = {
            "tenant_id": "t",
            "frame_id": "frm_abc",
        }
        fields.update(overrides)
        return RoutingRequest(**fields)  # type: ignore[arg-type]

    async def _check() -> None:
        port = make()
        assert isinstance(port, RepoGuidingAgentPort)
        first = await port.route(_request())
        assert isinstance(first, RoutingResult)
        second = await port.route(_request())
        assert second == first
        other = await port.route(_request(tenant_id="other", frame_id="frm_def"))
        assert other.tenant_id == "other"
        resolved = await port.resolve_scope("t", first.hints)
        assert isinstance(resolved, tuple)

    asyncio.run(_check())


class ScriptedRepoInventory:
    """Inventory port fake over canned entries. Reads and writes stay in memory."""

    def __init__(self, *entries: RepoEntry) -> None:
        self._entries: list[RepoEntry] = list(entries)

    async def list_repos(self, tenant_id: str) -> tuple[RepoEntry, ...]:
        """Return canned entries in stored order."""
        return tuple(self._entries)

    async def add_or_update(self, entry: RepoEntry) -> None:
        """Upsert one entry keyed by repo_root."""
        self._entries = [item for item in self._entries if item.repo_root != entry.repo_root]
        self._entries.append(entry)

    async def remove(self, repo_root: str) -> None:
        """Delete one entry by repo_root. Unknown roots fail closed."""
        kept = [item for item in self._entries if item.repo_root != repo_root]
        if len(kept) == len(self._entries):
            raise RepoInventoryError(f"unknown repo root: {repo_root}")
        self._entries = kept


def assert_repo_inventory_port_contract(make: Callable[[], RepoInventoryPort]) -> None:
    """Shared inventory shape: list, upsert, remove; unknown removal refuses."""

    async def _check() -> None:
        port = make()
        assert isinstance(port, RepoInventoryPort)
        entry = RepoEntry(
            repo_root="shop/checkout",
            service_names=("checkout-handler",),
            datasource_ids=("checkout",),
        )
        await port.add_or_update(entry)
        assert await port.list_repos("t") == (entry,)
        await port.add_or_update(entry)
        assert await port.list_repos("t") == (entry,)
        await port.remove("shop/checkout")
        assert await port.list_repos("t") == ()
        try:
            await port.remove("shop/missing")
            raise AssertionError("expected unknown-root refusal")
        except RepoInventoryError:
            pass

    asyncio.run(_check())


__all__ = [
    "ScriptedRepoGuidingAgent",
    "ScriptedRepoInventory",
    "assert_repo_guiding_port_contract",
    "assert_repo_inventory_port_contract",
]
