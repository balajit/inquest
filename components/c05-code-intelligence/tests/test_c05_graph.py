"""Graph unit tests: assembly, containment, and sidecar ingestion."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from inquest.code_intel import (
    CodeFactsDocument,
    CodeFactsResult,
    CodeGraphEdge,
    CodeGraphNode,
    CodeGraphPort,
    CodeGraphRequest,
    CodeGraphResult,
    CodeSidecarDocument,
    CodeSidecarEdge,
    CodeSidecarSymbol,
    CodeSymbol,
    GraphEdgeKind,
    OutcomeStatus,
    RevisionScope,
    SymbolKind,
    build_code_intelligence_services,
    parse_source,
    resolve_facts,
)

_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05"


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="fixture-repo", revision="abc123")


def _assemble(root: str, suffix: str) -> tuple[list[CodeGraphNode], list[CodeGraphEdge]]:
    base = _FIXTURES / root
    scope = _scope()
    documents = [
        CodeFactsDocument(path=str(path.relative_to(base)), text=path.read_text())
        for path in sorted(base.rglob(f"*{suffix}"))
    ]
    symbols = []
    for document in documents:
        symbols.extend(parse_source(scope, document.path, document.text).symbols)
    facts = resolve_facts(documents, symbols, scope)
    result = assemble_graph(documents, symbols, facts)
    return result.nodes, result.edges


def assemble_graph(
    documents: list[CodeFactsDocument], symbols: list[CodeSymbol], facts: CodeFactsResult
) -> CodeGraphResult:
    """Assemble through the service, mirroring production composition."""
    _, _, graph, _, _, _ = build_code_intelligence_services()
    _ = documents
    return graph.assemble(
        CodeGraphRequest(
            scope=_scope(), symbols=symbols, calls=facts.calls, accesses=facts.field_accesses
        )
    )


def test_fixture_graph_counts() -> None:
    """Shop projects assemble with symbols as nodes and facts as edges."""
    py_nodes, py_edges = _assemble("sample-python", ".py")
    assert len(py_nodes) == 29
    assert [e.kind for e in py_edges].count(GraphEdgeKind.CONTAINS) == 10
    assert [e.kind for e in py_edges].count(GraphEdgeKind.CALLS) == 26
    assert [e.kind for e in py_edges].count(GraphEdgeKind.READS) == 16
    assert [e.kind for e in py_edges].count(GraphEdgeKind.WRITES) == 2
    java_nodes, java_edges = _assemble("sample-java", ".java")
    assert len(java_nodes) == 47
    assert [e.kind for e in java_edges].count(GraphEdgeKind.CONTAINS) == 29
    assert [e.kind for e in java_edges].count(GraphEdgeKind.CALLS) == 17
    assert [e.kind for e in java_edges].count(GraphEdgeKind.READS) == 11
    assert [e.kind for e in java_edges].count(GraphEdgeKind.WRITES) == 7


def test_containment_links_members_to_types_only() -> None:
    """Methods nest under their class; module members stay roots."""
    nodes, edges = _assemble("sample-python", ".py")
    by_name = {node.ref.qualified_name: node.ref for node in nodes}
    contains = [e for e in edges if e.kind is GraphEdgeKind.CONTAINS]
    total = next(e for e in contains if e.display == "shop.models.Product.total")
    assert total.source == by_name["shop.models.Product"]
    assert total.target == by_name["shop.models.Product.total"]
    assert total.status is OutcomeStatus.RESOLVED
    assert not [e for e in contains if e.display == "shop.store.load_catalog"]


def test_call_edges_keep_status_and_targets() -> None:
    """Resolved calls carry refs; unresolved calls keep names with no target."""
    _, edges = _assemble("sample-python", ".py")
    (find,) = [e for e in edges if e.display == "store.find"]
    assert find.kind is GraphEdgeKind.CALLS
    assert find.status is OutcomeStatus.RESOLVED
    assert find.target is not None
    assert find.target.qualified_name == "shop.store.ProductStore.find"
    (chained,) = [e for e in edges if e.display == "product.status.is_buyable"]
    assert chained.status is OutcomeStatus.UNRESOLVED
    assert chained.target is None


def test_writes_become_write_edges() -> None:
    """Field writes map to WRITES; reads map to READS."""
    _, edges = _assemble("sample-python", ".py")
    (write,) = [e for e in edges if e.kind is GraphEdgeKind.WRITES and e.display == "tax_rate"]
    assert write.source.qualified_name == "shop.service.PricingService.__init__"
    assert write.target is not None


def test_duplicate_facts_emit_one_edge() -> None:
    """Identical facts dedupe; assembly never double-counts one site."""
    scope = _scope()
    text = "def f() -> None:\n    pass\ndef g() -> None:\n    f()\n"
    documents = [CodeFactsDocument(path="m.py", text=text)]
    symbols = parse_source(scope, "m.py", text).symbols
    facts = resolve_facts(documents, symbols, scope)
    (call,) = facts.calls
    request = CodeGraphRequest(scope=scope, symbols=symbols, calls=[call, call], accesses=[])
    _, _, graph, _, _, _ = build_code_intelligence_services()
    assert len(graph.assemble(request).edges) == 1


def test_service_implements_port() -> None:
    """The builder exposes graph assembly as a port."""
    _, _, graph, _, _, _ = build_code_intelligence_services()
    assert isinstance(graph, CodeGraphPort)


def _inline_corpus() -> tuple[
    list[CodeFactsDocument], list[CodeSymbol], CodeFactsResult, RevisionScope
]:
    scope = _scope()
    text = "from util import helper\nclass A:\n    def go(self) -> None:\n        helper()\n"
    documents = [CodeFactsDocument(path="m.py", text=text)]
    symbols = parse_source(scope, "m.py", text).symbols
    facts = resolve_facts(documents, symbols, scope)
    return documents, symbols, facts, scope


def test_sidecar_adds_external_names() -> None:
    """Sidecar-only symbols append with spanless refs; edges resolve to them."""
    _, symbols, facts, scope = _inline_corpus()
    (unresolved,) = [c for c in facts.calls if c.callee_name == "helper"]
    assert unresolved.callee is None
    sidecar = CodeSidecarDocument(
        scope=scope,
        symbols=[
            CodeSidecarSymbol(
                path="util.py",
                qualified_name="util.helper",
                name="helper",
                kind=SymbolKind.FUNCTION,
                start_line=1,
                end_line=3,
            )
        ],
        edges=[
            CodeSidecarEdge(
                kind=GraphEdgeKind.CALLS,
                source="m.A.go",
                target="util.helper",
                display="helper",
                line=4,
                status=OutcomeStatus.RESOLVED,
            )
        ],
    )
    _, _, graph, _, _, _ = build_code_intelligence_services()
    result = graph.assemble(
        CodeGraphRequest(
            scope=scope, symbols=symbols, calls=facts.calls, accesses=[], sidecars=[sidecar]
        )
    )
    added = next(n for n in result.nodes if n.ref.qualified_name == "util.helper")
    assert added.ref.path == "util.py"
    assert added.path == "util.py"
    refined = [e for e in result.edges if e.display == "helper" and e.target is not None]
    assert len(refined) == 1
    assert refined[0].target is not None
    assert refined[0].target.qualified_name == "util.helper"
    assert refined[0].status is OutcomeStatus.RESOLVED
    assert len([e for e in result.edges if e.display == "helper"]) == 2


def test_sidecar_conflict_keeps_parsed() -> None:
    """Same qualified name from both sides: the parsed span always wins."""
    _, symbols, facts, scope = _inline_corpus()
    parsed = next(s for s in symbols if s.ref.qualified_name == "m.A.go")
    sidecar = CodeSidecarDocument(
        scope=scope,
        symbols=[
            CodeSidecarSymbol(
                path="other.py",
                qualified_name="m.A.go",
                name="go",
                kind=SymbolKind.FUNCTION,
                start_line=10,
                end_line=12,
            )
        ],
        edges=[],
    )
    _, _, graph, _, _, _ = build_code_intelligence_services()
    result = graph.assemble(
        CodeGraphRequest(
            scope=scope, symbols=symbols, calls=facts.calls, accesses=[], sidecars=[sidecar]
        )
    )
    assert len([n for n in result.nodes if n.ref.qualified_name == "m.A.go"]) == 2
    assert len([n for n in result.nodes if n.ref.path == "m.py"]) == 3
    assert next(n for n in result.nodes if n.ref.qualified_name == "m.A.go").ref == parsed.ref


def test_sidecar_scope_mismatch_fails_closed() -> None:
    """A sidecar pinned to another revision never merges silently."""
    _, symbols, facts, scope = _inline_corpus()
    sidecar = CodeSidecarDocument(
        scope=RevisionScope(repo_ref="fixture-repo", revision="other"),
        symbols=[],
        edges=[],
    )
    _, _, graph, _, _, _ = build_code_intelligence_services()
    with pytest.raises(ValueError, match="sidecar scope"):
        graph.assemble(
            CodeGraphRequest(
                scope=scope, symbols=symbols, calls=facts.calls, accesses=[], sidecars=[sidecar]
            )
        )


def test_sidecar_version_is_pinned() -> None:
    """Unknown sidecar schemas are rejected at the boundary, not parsed around."""
    with pytest.raises(ValidationError):
        CodeSidecarDocument(
            sidecar_version="c05-graph/v2",  # type: ignore[arg-type]
            scope=_scope(),
            symbols=[],
            edges=[],
        )


def test_sidecar_containment_is_derived_not_shipped() -> None:
    """Shipped containment edges are ignored; the assembler derives its own."""
    _, symbols, facts, scope = _inline_corpus()
    sidecar = CodeSidecarDocument(
        scope=scope,
        symbols=[],
        edges=[
            CodeSidecarEdge(
                kind=GraphEdgeKind.CONTAINS,
                source="m.A",
                target="m.A.go",
                display="m.A.go",
                line=3,
                status=OutcomeStatus.RESOLVED,
            )
        ],
    )
    _, _, graph, _, _, _ = build_code_intelligence_services()
    result = graph.assemble(
        CodeGraphRequest(
            scope=scope, symbols=symbols, calls=facts.calls, accesses=[], sidecars=[sidecar]
        )
    )
    derived = [e for e in result.edges if e.kind is GraphEdgeKind.CONTAINS]
    assert len(derived) == 1
    assert derived[0].source.qualified_name == "m.A"
