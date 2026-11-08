"""Integration: language extractors hand tables to the common layer over real trees.

Walks the sample database projects exactly like the operator scan does:
checkout read, Java and Python mapping extraction, DDL parse, config
datasource detection, then one proposal per project. Needs no live backend;
it proves the file-tree handoff the scan route will drive.
"""

from __future__ import annotations

from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "c05"


def _proposal_for(project: str) -> object:
    from inquest.code_intel import (
        JavaDbMappingDocument,
        PythonDbMappingDocument,
        build_proposal,
        extract_java_mappings,
        extract_python_mappings,
        parse_ddl,
    )
    from inquest.code_intel.java.db_mapping import JavaDbMappingRequest
    from inquest.code_intel.python.db_mapping import PythonDbMappingRequest
    from inquest.code_intel.resources import detect_datasources, merge_configs, order_configs
    from inquest.runtime.checkout import read_checkout

    root = FIXTURES / project
    corpus = read_checkout(root)
    assert corpus.skipped == ()
    java_docs = [
        JavaDbMappingDocument(path=doc.path, text=doc.text)
        for doc in corpus.facts_docs
        if doc.path.endswith(".java")
    ]
    java_docs.extend(
        JavaDbMappingDocument(path=path.relative_to(root).as_posix(), text=path.read_text())
        for path in sorted(root.rglob("*.xml"))
    )
    java_docs.extend(JavaDbMappingDocument(path=doc.path, text=doc.text) for doc in corpus.ddl_docs)
    python_docs = [
        PythonDbMappingDocument(path=doc.path, text=doc.text)
        for doc in corpus.facts_docs
        if doc.path.endswith(".py")
    ]
    java_result = extract_java_mappings(JavaDbMappingRequest(documents=java_docs))
    python_result = extract_python_mappings(PythonDbMappingRequest(documents=python_docs))
    ddl_tables = [
        table.table_ref.table_name for doc in corpus.ddl_docs for table in parse_ddl(doc.text)
    ]
    merged = merge_configs(order_configs(corpus.configs))
    detected, unrecognized = detect_datasources([(entry.key, entry.value) for entry in merged])
    assert unrecognized == ()
    findings = [*java_result.findings, *python_result.findings]
    return build_proposal(
        project,
        findings,
        datasource_kinds=[finding.kind for finding in detected],
        datasource_keys=[finding.key for finding in detected],
        ddl_tables=ddl_tables,
        unknown_tables=[*java_result.unknown_tables, *python_result.unknown_tables],
    )


def test_java_project_scans_to_owned_tables() -> None:
    """The Java landscape names its tables; dynamics stay unknown."""
    proposal = _proposal_for("sample-java-db")
    assert proposal.datasource_kinds == ("postgresql",)
    assert proposal.owned_tables == ("Customer", "Order", "audit_log", "order_line", "orders")
    assert "UnknownRepository" in proposal.unknown_tables
    assert "OrderDao.countBy" in proposal.unknown_tables
    assert "db/migration/V3__audit.sql" in proposal.unknown_tables


def test_python_project_scans_to_owned_tables() -> None:
    """The Python landscape names its tables; dynamics stay unknown."""
    proposal = _proposal_for("sample-python-db")
    assert proposal.owned_tables == ("orders", "shipments")
    assert "Ledger" in proposal.unknown_tables
    assert "dynamic_orders" in proposal.unknown_tables
    assert "storedb/alembic/versions/abc123_audit.py" in proposal.unknown_tables
