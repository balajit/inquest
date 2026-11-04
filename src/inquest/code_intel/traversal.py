"""Cross-repo traversal. Bounded walks over merged code graphs.

Traversal merges any number of graphs — one repo or many — and walks call
edges from entry qualified names. Node identity is scope plus qualified
name, so the same path in two checkouts never collides and repos link
whenever one corpus resolves into another's names. Only resolved edges are
followed; unresolved calls surface as the frontier rather than a guess.
Reverse walks follow incoming calls plus reads and writes, so both callers
and readers of a node are reachable.

Bounds are fail-safe, not advisory: max_depth caps edge hops from each
entry, max_nodes caps visited nodes, and both stop expansion deterministically
in breadth-first order when reached.
"""

from __future__ import annotations

from collections import deque
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.graph import CodeGraphEdge, CodeGraphNode, CodeGraphResult, GraphEdgeKind
from inquest.code_intel.model import RevisionScope
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class TraversalDirection(StrEnum):
    """Walk direction. Reverse reaches callers and readers."""

    FORWARD = "forward"
    REVERSE = "reverse"


class CodeTraversalRequest(BaseModel):
    """Walk call edges from entry points across merged graphs."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope = Field(description="Primary repo pin; walk may cross scopes via refs.")
    entry_points: list[str] = Field(
        default_factory=list, description="Qualified names to start from."
    )
    graphs: list[CodeGraphResult] = Field(default_factory=list)
    direction: TraversalDirection = Field(default=TraversalDirection.FORWARD)
    max_depth: int = Field(default=6, ge=0, description="Edge hops from each entry.")
    max_nodes: int = Field(default=500, ge=1, description="Visited node cap.")


class CodeTraversalResult(BaseModel):
    """Visited nodes, traversed edges, frontier, and missing entries."""

    model_config = ConfigDict(frozen=True)

    visited: list[CodeGraphNode] = Field(default_factory=list)
    edges: list[CodeGraphEdge] = Field(default_factory=list)
    frontier: list[CodeGraphEdge] = Field(
        default_factory=list, description="Unresolved calls met along the walk."
    )
    missing: list[str] = Field(default_factory=list, description="Entry points found in no graph.")


@runtime_checkable
class CodeTraversalPort(Protocol):
    """Walk merged graphs from entry points. Pure function of the request."""

    def traverse(self, request: CodeTraversalRequest) -> CodeTraversalResult:
        """Return visited nodes, traversed edges, frontier, and missing entries."""
        ...


def _node_key(scope: RevisionScope, qualified: str) -> tuple[str, str, str]:
    """Scope-pinned identity. Same path in two checkouts never collides."""
    return (scope.repo_ref, scope.revision, qualified)


@traced("code.traverse_graph")
@timed("code.traverse_graph")
def traverse_graph(request: CodeTraversalRequest) -> CodeTraversalResult:
    """Breadth-first walk over merged graphs, bounded by depth and node count."""
    logger.debug(
        "traversal request received graphs=%d entries=%d direction=%s max_depth=%d max_nodes=%d",
        len(request.graphs),
        len(request.entry_points),
        request.direction.value,
        request.max_depth,
        request.max_nodes,
    )
    nodes: dict[tuple[str, str, str], CodeGraphNode] = {}
    for graph in request.graphs:
        for node in graph.nodes:
            nodes.setdefault(_node_key(node.ref.scope, node.ref.qualified_name), node)
    forward: dict[tuple[str, str, str], list[CodeGraphEdge]] = {}
    reverse: dict[tuple[str, str, str], list[CodeGraphEdge]] = {}
    for graph in request.graphs:
        for edge in graph.edges:
            if (
                edge.kind is not GraphEdgeKind.CALLS
                and request.direction is TraversalDirection.FORWARD
            ):
                continue
            if edge.target is None and request.direction is TraversalDirection.REVERSE:
                continue
            source = _node_key(edge.source.scope, edge.source.qualified_name)
            forward.setdefault(source, []).append(edge)
            if edge.target is not None:
                target = _node_key(edge.target.scope, edge.target.qualified_name)
                reverse.setdefault(target, []).append(edge)
    follow = reverse if request.direction is TraversalDirection.REVERSE else forward
    visited: dict[tuple[str, str, str], CodeGraphNode] = {}
    seen_edges: set[tuple[str, str, str, str, int]] = set()
    edges: list[CodeGraphEdge] = []
    frontier: list[CodeGraphEdge] = []
    missing: list[str] = []
    queue: deque[tuple[tuple[str, str, str], int]] = deque()
    for entry in request.entry_points:
        matches = [key for key in nodes if key[2] == entry]
        if not matches:
            missing.append(entry)
            continue
        for key in sorted(matches):
            if key not in visited and len(visited) < request.max_nodes:
                visited[key] = nodes[key]
                queue.append((key, 0))
    while queue:
        key, depth = queue.popleft()
        if depth >= request.max_depth:
            continue
        for edge in follow.get(key, []):
            signature = (
                edge.kind.value,
                edge.source.qualified_name,
                edge.target.qualified_name if edge.target else "",
                edge.display,
                edge.line,
            )
            if signature in seen_edges:
                continue
            seen_edges.add(signature)
            if request.direction is TraversalDirection.FORWARD and edge.target is None:
                frontier.append(edge)
                continue
            other = edge.source if request.direction is TraversalDirection.REVERSE else edge.target
            if other is None:
                continue
            other_key = _node_key(other.scope, other.qualified_name)
            if other_key not in nodes or other_key in visited:
                continue
            if len(visited) >= request.max_nodes:
                continue
            edges.append(edge)
            visited[other_key] = nodes[other_key]
            queue.append((other_key, depth + 1))
    return CodeTraversalResult(
        visited=[visited[key] for key in visited],
        edges=edges,
        frontier=frontier,
        missing=missing,
    )


class CodeTraversalService:
    """Traversal port implementation. Walks are in-memory and stateless."""

    @traced("code.traversal.traverse")
    @timed("code.traversal.traverse")
    def traverse(self, request: CodeTraversalRequest) -> CodeTraversalResult:
        """Walk merged graphs from the request's entries. Pure function."""
        result = traverse_graph(request)
        if result.missing:
            logger.warning(
                "entry points missing names=%s direction=%s",
                bounded(result.missing),
                request.direction.value,
            )
        logger.info(
            "traversal completed entries=%d visited=%d edges=%d frontier=%d missing=%d",
            len(request.entry_points),
            len(result.visited),
            len(result.edges),
            len(result.frontier),
            len(result.missing),
        )
        return result


__all__ = [
    "CodeTraversalPort",
    "CodeTraversalRequest",
    "CodeTraversalResult",
    "CodeTraversalService",
    "TraversalDirection",
    "traverse_graph",
]
