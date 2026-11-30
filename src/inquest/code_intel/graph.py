"""Code graph assembly. Symbols become nodes; facts become edges.

Assembly is a pure function of parsed symbols plus resolved facts: containment
edges derive from qualified names, call edges carry their resolution status,
and field accesses become read/write edges. Unresolved calls keep their
display name with no target rather than a guess; code-to-table edges are not
graph edges and belong to table linking.

Sidecars are precomputed symbol/edge records from an external fast pass,
ingested at the boundary. A sidecar merges only when its schema version and
pinned scope match the request exactly; anything else fails closed. Parsed
symbols win name conflicts, and merged output keeps parsed order first for a
deterministic graph.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.facts import CallEdge, FieldAccess
from inquest.code_intel.model import CodeSymbol, OutcomeStatus, RevisionScope, SymbolKind, SymbolRef
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class GraphEdgeKind(StrEnum):
    """Closed edge vocabulary. Code-to-code only; tables link elsewhere."""

    CONTAINS = "contains"
    CALLS = "calls"
    READS = "reads"
    WRITES = "writes"


class CodeGraphNode(BaseModel):
    """One graph node. Identity is the symbol ref; spans locate it."""

    model_config = ConfigDict(frozen=True)

    ref: SymbolRef = Field(description="Stable identity.")
    path: str = Field(min_length=1, description="Repo-relative file path.")
    name: str = Field(min_length=1, description="Bare symbol name.")
    kind: SymbolKind = Field(description="Closed kind.")
    start_line: int = Field(ge=1, description="First line, 1-indexed.")
    end_line: int = Field(ge=1, description="Last line, 1-indexed.")


class CodeGraphEdge(BaseModel):
    """One directed edge. Missing targets stay missing, never guessed."""

    model_config = ConfigDict(frozen=True)

    kind: GraphEdgeKind = Field(description="Edge kind.")
    source: SymbolRef = Field(description="Edge origin.")
    target: SymbolRef | None = Field(default=None, description="Edge target; None when unresolved.")
    display: str = Field(min_length=1, description="Human-readable edge label.")
    line: int = Field(ge=1, description="Edge line, 1-based.")
    status: OutcomeStatus = Field(description="Resolution certainty.")


class CodeSidecarSymbol(BaseModel):
    """One externally recorded symbol with natural declaration identity."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    qualified_name: str = Field(min_length=1, description="E.g. pkg.Cls#method.")
    name: str = Field(min_length=1, description="Bare symbol name.")
    kind: SymbolKind = Field(description="Closed kind.")
    start_line: int = Field(ge=1, description="First line, 1-indexed.")
    end_line: int = Field(ge=1, description="Last line, 1-indexed.")
    declaration_discriminator: str = Field(default="", description="Overload discriminator.")


class CodeSidecarEdge(BaseModel):
    """One externally recorded edge, endpoints named by qualified name."""

    model_config = ConfigDict(frozen=True)

    kind: GraphEdgeKind = Field(description="Edge kind; containment is derived, never shipped.")
    source: str = Field(min_length=1, description="Caller qualified name.")
    target: str | None = Field(default=None, description="Callee qualified name, if known.")
    display: str = Field(min_length=1, description="Human-readable edge label.")
    line: int = Field(ge=1, description="Edge line, 1-based.")
    status: OutcomeStatus = Field(description="External tool's certainty.")


class CodeSidecarDocument(BaseModel):
    """One versioned sidecar. Scope must pin the request's revision exactly."""

    model_config = ConfigDict(frozen=True)

    sidecar_version: Literal["c05-graph/v1"] = Field(
        default="c05-graph/v1", description="Sidecar schema version."
    )
    scope: RevisionScope = Field(description="Pinned checkout the records describe.")
    symbols: list[CodeSidecarSymbol] = Field(default_factory=list)
    edges: list[CodeSidecarEdge] = Field(default_factory=list)


class CodeGraphRequest(BaseModel):
    """Assemble a graph from symbols, facts, and optional sidecars."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope = Field(description="Pinned checkout being graphed.")
    symbols: list[CodeSymbol] = Field(description="Parsed symbols, in walk order.")
    calls: list[CallEdge] = Field(default_factory=list, description="Resolved calls.")
    accesses: list[FieldAccess] = Field(default_factory=list, description="Resolved accesses.")
    sidecars: list[CodeSidecarDocument] = Field(default_factory=list)


class CodeGraphResult(BaseModel):
    """Assembled graph. Nodes first, then containment, calls, and accesses."""

    model_config = ConfigDict(frozen=True)

    nodes: list[CodeGraphNode] = Field(default_factory=list)
    edges: list[CodeGraphEdge] = Field(default_factory=list)


@runtime_checkable
class CodeGraphPort(Protocol):
    """Assemble a code graph. Pure function of the request."""

    def assemble(self, request: CodeGraphRequest) -> CodeGraphResult:
        """Return nodes and edges for the request's symbols and facts."""
        ...


def _node_for(symbol: CodeSymbol) -> CodeGraphNode:
    """Project one parsed symbol onto a graph node."""
    return CodeGraphNode(
        ref=symbol.ref,
        path=symbol.path,
        name=symbol.name,
        kind=symbol.kind,
        start_line=symbol.start_line,
        end_line=symbol.end_line,
    )


def _sidecar_ref(scope: RevisionScope, symbol: CodeSidecarSymbol) -> SymbolRef:
    """Build a natural identity for a sidecar declaration."""
    return SymbolRef(
        scope=scope,
        path=symbol.path,
        qualified_name=symbol.qualified_name,
        kind=symbol.kind,
        declaration_discriminator=symbol.declaration_discriminator,
    )


def _parent_name(qualified_name: str) -> str | None:
    """Owning type of a member, or None for module-level symbols."""
    owner, separator, _ = qualified_name.rpartition("#")
    if separator:
        return owner
    owner, _, _ = qualified_name.rpartition(".")
    return owner or None


@traced("code.assemble_graph")
@timed("code.assemble_graph")
def assemble_graph(request: CodeGraphRequest) -> CodeGraphResult:
    """Merge symbols, facts, and validated sidecars into one graph.

    Sidecars whose scope differs from the request fail closed with ValueError;
    parsed symbols win qualified-name conflicts; output order is parsed nodes,
    sidecar nodes, containment edges, call edges, then access edges.
    """
    logger.debug(
        "graph request received repo_ref=%s revision=%s symbol_count=%d sidecar_count=%d",
        request.scope.repo_ref,
        request.scope.revision,
        len(request.symbols),
        len(request.sidecars),
    )
    for sidecar in request.sidecars:
        if sidecar.scope != request.scope:
            logger.error(
                "sidecar scope rejected sidecar=%s@%s request=%s@%s",
                sidecar.scope.repo_ref,
                sidecar.scope.revision,
                request.scope.repo_ref,
                request.scope.revision,
            )
            raise ValueError(
                "sidecar scope does not match request scope: "
                f"{sidecar.scope.repo_ref}@{sidecar.scope.revision}"
            )
    nodes: list[CodeGraphNode] = [_node_for(symbol) for symbol in request.symbols]
    known = {(node.ref.path, node.ref.qualified_name) for node in nodes}
    sidecar_refs: dict[str, SymbolRef] = {}
    for sidecar in request.sidecars:
        for record in sidecar.symbols:
            sidecar_refs.setdefault(record.qualified_name, _sidecar_ref(request.scope, record))
            if (record.path, record.qualified_name) in known:
                continue
            known.add((record.path, record.qualified_name))
            nodes.append(
                CodeGraphNode(
                    ref=sidecar_refs[record.qualified_name],
                    path=record.path,
                    name=record.name,
                    kind=record.kind,
                    start_line=record.start_line,
                    end_line=record.end_line,
                )
            )
    by_name = {node.ref.qualified_name: node.ref for node in nodes}
    edges: list[CodeGraphEdge] = []
    for node in nodes:
        parent = _parent_name(node.ref.qualified_name)
        if parent is not None and parent in by_name:
            edges.append(
                CodeGraphEdge(
                    kind=GraphEdgeKind.CONTAINS,
                    source=by_name[parent],
                    target=node.ref,
                    display=node.ref.qualified_name,
                    line=node.start_line,
                    status=OutcomeStatus.RESOLVED,
                )
            )
    seen: set[tuple[str, str, str | None, str, int]] = set()
    for call in request.calls:
        key = (
            "calls",
            call.caller.qualified_name,
            _ref_name(call.callee),
            call.callee_name,
            call.line,
        )
        if key in seen:
            continue
        seen.add(key)
        edges.append(
            CodeGraphEdge(
                kind=GraphEdgeKind.CALLS,
                source=call.caller,
                target=call.callee,
                display=call.callee_name,
                line=call.line,
                status=call.status,
            )
        )
    for access in request.accesses:
        kind = GraphEdgeKind.WRITES if access.write else GraphEdgeKind.READS
        key = (
            kind.value,
            access.accessor.qualified_name,
            _ref_name(access.field),
            access.name,
            access.line,
        )
        if key in seen:
            continue
        seen.add(key)
        edges.append(
            CodeGraphEdge(
                kind=kind,
                source=access.accessor,
                target=access.field,
                display=access.name,
                line=access.line,
                status=access.status,
            )
        )
    for sidecar in request.sidecars:
        for entry in sidecar.edges:
            if entry.kind is GraphEdgeKind.CONTAINS:
                continue
            source = by_name.get(entry.source, sidecar_refs.get(entry.source))
            target = (
                by_name.get(entry.target, sidecar_refs.get(entry.target))
                if entry.target is not None
                else None
            )
            if source is None or (entry.target is not None and target is None):
                continue
            key = (
                entry.kind.value,
                source.qualified_name,
                _ref_name(target),
                entry.display,
                entry.line,
            )
            if key in seen:
                continue
            seen.add(key)
            edges.append(
                CodeGraphEdge(
                    kind=entry.kind,
                    source=source,
                    target=target,
                    display=entry.display,
                    line=entry.line,
                    status=entry.status,
                )
            )
    return CodeGraphResult(nodes=nodes, edges=edges)


def _ref_name(ref: SymbolRef | None) -> str | None:
    """Qualified name or None, for dedupe keys."""
    return ref.qualified_name if ref is not None else None


class CodeGraphService:
    """Graph port implementation. Assembly is in-memory and stateless."""

    @traced("code.graph.assemble")
    @timed("code.graph.assemble")
    def assemble(self, request: CodeGraphRequest) -> CodeGraphResult:
        """Assemble nodes and edges for the request. Pure function of inputs."""
        result = assemble_graph(request)
        logger.info(
            "graph assembled repo_ref=%s revision=%s nodes=%d edges=%d",
            request.scope.repo_ref,
            request.scope.revision,
            len(result.nodes),
            len(result.edges),
        )
        return result


__all__ = [
    "CodeGraphEdge",
    "CodeGraphNode",
    "CodeGraphPort",
    "CodeGraphRequest",
    "CodeGraphResult",
    "CodeGraphService",
    "CodeSidecarDocument",
    "CodeSidecarEdge",
    "CodeSidecarSymbol",
    "GraphEdgeKind",
    "assemble_graph",
]
