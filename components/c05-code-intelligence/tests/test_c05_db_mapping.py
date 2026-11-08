"""Db mapping value tests: closed kinds, frozen findings, sorted proposals."""

from __future__ import annotations

import pytest

from inquest.code_intel import (
    DbMappingFinding,
    DbMappingKind,
    DbTouchpointProposal,
    build_proposal,
)


def test_mapping_kinds_cover_java_and_python_signals() -> None:
    """Every framework signal from the design has a closed kind value."""
    names = {kind.value for kind in DbMappingKind}
    assert {
        "entity-table",
        "entity-column",
        "join-column",
        "repository-table",
        "template-sql",
        "mapper-statement",
        "persistence-unit",
        "model-table",
        "model-column",
        "raw-sql",
        "engine-url",
        "settings-database",
        "manager-query",
        "migration-table",
        "config-datasource",
        "jndi-name",
        "ddl-table",
    } <= names


def test_findings_are_frozen() -> None:
    """Findings never mutate in place; copies carry the change."""
    finding = DbMappingFinding(
        kind=DbMappingKind.ENTITY_TABLE,
        table="orders",
        symbol="Order",
        path="model/Order.java",
        line=12,
    )
    moved = finding.model_copy(update={"table": "order_item"})
    assert finding.table == "orders"
    assert moved.table == "order_item"


def test_proposal_aggregates_and_sorts() -> None:
    """Owned tables union findings, DDL, and operations; everything sorts."""
    proposal = build_proposal(
        "billing-checkout",
        findings=(
            DbMappingFinding(
                kind=DbMappingKind.ENTITY_TABLE,
                table="orders",
                symbol="Order",
                path="model/Order.java",
                line=12,
            ),
            DbMappingFinding(
                kind=DbMappingKind.ENTITY_COLUMN,
                table="orders",
                column="order_id",
                symbol="Order",
                path="model/Order.java",
                line=15,
            ),
        ),
        datasource_kinds=("postgresql",),
        datasource_keys=("spring.datasource.url",),
        ddl_tables=("order_item", "orders"),
        operation_tables=("orders",),
        unknown_tables=("audit_log",),
    )
    assert proposal.owned_tables == ("order_item", "orders")
    assert proposal.candidate_terms == ("order_id", "orders")
    assert proposal.unknown_tables == ("audit_log",)
    assert not proposal.is_empty()


def test_empty_table_findings_stay_out_of_owned() -> None:
    """Unresolvable findings never guess a table; the caller names the gap."""
    proposal = build_proposal(
        "billing-checkout",
        findings=(
            DbMappingFinding(
                kind=DbMappingKind.TEMPLATE_SQL,
                symbol="OrderDao",
                path="dao/OrderDao.java",
                line=40,
            ),
        ),
        unknown_tables=("audit_log",),
    )
    assert proposal.owned_tables == ()
    assert proposal.candidate_terms == ()
    assert proposal.unknown_tables == ("audit_log",)
    assert not proposal.is_empty()


def test_empty_proposal_is_valid() -> None:
    """Scanned-clean is an explicit empty section, never an absent one."""
    assert build_proposal("billing-checkout").is_empty()


def test_blank_repo_root_fails_closed() -> None:
    """The anchor is required; a blank root refuses with a named error."""
    with pytest.raises(ValueError, match="repo_root"):
        build_proposal("   ")


def test_proposal_is_frozen() -> None:
    """Proposals never mutate in place."""
    proposal = DbTouchpointProposal(repo_root="billing-checkout")
    assert proposal.is_empty()
    assert proposal.model_copy(update={"repo_root": "other"}).repo_root == "other"
    assert proposal.repo_root == "billing-checkout"
