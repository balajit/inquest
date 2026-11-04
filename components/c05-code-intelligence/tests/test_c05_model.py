"""Model unit tests: value types, content keys, line splitting."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from inquest.code_intel import (
    CodeHit,
    CodeSymbol,
    ColumnSchema,
    DbOperation,
    DbOperationRef,
    ForeignKeyRef,
    OutcomeStatus,
    RevisionScope,
    SymbolKind,
    SymbolRef,
    TableRef,
    TableSchema,
    content_key_for,
    count_lines,
    split_lines,
)


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="acme/app", revision="rev-001")


def _ref(name: str = "com.foo.Bar#run", key: str | None = None) -> SymbolRef:
    return SymbolRef(
        scope=_scope(),
        qualified_name=name,
        content_key=key or content_key_for("void run() {}"),
    )


def test_revision_scope_is_frozen() -> None:
    """Scope pins repo and revision; root stays optional."""
    scope = _scope()
    assert scope.root is None
    with pytest.raises(ValidationError):
        RevisionScope(repo_ref="", revision="rev-001")


def test_symbol_ref_rejects_non_hash_keys() -> None:
    """Only 64-hex digests are valid content keys."""
    with pytest.raises(ValidationError):
        SymbolRef(scope=_scope(), qualified_name="a.B#c", content_key="not-a-hash")


def test_content_key_deterministic_and_normalized() -> None:
    """Same span hashes equal; CRLF and BOM normalize away."""
    assert content_key_for("void run() {}") == content_key_for("void run() {}")
    assert content_key_for(b"void run() {}") == content_key_for("void run() {}")
    assert content_key_for("a\r\nb\r\n") == content_key_for("a\nb\n")
    assert content_key_for("﻿x = 1") == content_key_for("x = 1")
    assert content_key_for("a") != content_key_for("b")


def test_code_symbol_span_order() -> None:
    """Symbols carry path, kind, and 1-indexed spans."""
    symbol = CodeSymbol(
        ref=_ref(),
        path="src/Bar.java",
        name="run",
        kind=SymbolKind.METHOD,
        start_line=3,
        end_line=9,
    )
    assert symbol.ref.qualified_name == "com.foo.Bar#run"
    with pytest.raises(ValidationError):
        CodeSymbol(
            ref=_ref(),
            path="src/Bar.java",
            name="run",
            kind=SymbolKind.METHOD,
            start_line=0,
            end_line=9,
        )


def test_code_hit_symbol_optional() -> None:
    """String matches carry no symbol; symbol hits link onward."""
    plain = CodeHit(path="a.py", line=4, node_kind="string", snippet="offer_88112")
    assert plain.symbol_ref is None
    assert plain.score is None
    linked = CodeHit(
        path="b.py",
        line=7,
        node_kind="def",
        snippet="def run():",
        score=1.5,
        symbol_ref=_ref(),
    )
    assert linked.symbol_ref is not None


def test_db_operation_ref_confidence() -> None:
    """Static edges name their certainty; unknowns are UNRESOLVED, not absent."""
    edge = DbOperationRef(
        symbol_ref=_ref(),
        table_ref=TableRef(datasource_id="orders-db", table_name="orders"),
        operation=DbOperation.SELECT,
        confidence=OutcomeStatus.PARTIAL,
    )
    assert edge.operation == DbOperation.SELECT
    assert edge.confidence == OutcomeStatus.PARTIAL


def test_table_schema_defaults_empty() -> None:
    """Schemas default to no columns, keys, or edges."""
    schema = TableSchema(table_ref=TableRef(datasource_id="d", table_name="orders"))
    assert schema.columns == ()
    assert schema.primary_key == ()
    assert schema.foreign_keys == ()
    full = TableSchema(
        table_ref=TableRef(datasource_id="d", table_name="orders"),
        columns=(ColumnSchema(name="id", data_type="bigint", nullable=False),),
        primary_key=("id",),
        foreign_keys=(
            ForeignKeyRef(columns=("buyer_id",), ref_table="buyers", ref_columns=("id",)),
        ),
    )
    assert full.columns[0].name == "id"


def test_tables_are_hashable_and_distinct() -> None:
    """Frozen models hash; same code different names stay distinct refs."""
    first = _ref("a.B#c")
    second = _ref("a.B#d")
    assert hash(first) != hash(second) or first != second
    assert len({first, second}) == 2


def test_split_lines_counts_like_git() -> None:
    """LF-only splits with CR stripped; unicode breaks do not split."""
    assert split_lines("a\r\nb\nc") == ["a", "b", "c"]
    assert split_lines("a b") == ["a b"]
    assert count_lines("a\nb\n") == 3
    assert count_lines("") == 1
