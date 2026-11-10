"""Declared database touchpoints. Static names only, never live connections.

A checkout declares its database touchpoints through framework mappings:
annotation-mapped entities, repository interfaces, model classes, mapper
files, and configuration keys. This module holds the frozen finding shapes
plus a pure aggregator that folds them into one review-ready proposal.
Extractors arrive later; the shapes land first so review, registry, and
vocabulary have something stable to build on.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class DbMappingKind(StrEnum):
    """Closed mapping vocabulary. One value per framework signal."""

    ENTITY_TABLE = "entity-table"
    ENTITY_COLUMN = "entity-column"
    ENTITY_ID = "entity-id"
    EMBEDDABLE = "embeddable"
    JOIN_COLUMN = "join-column"
    JOIN_TABLE = "join-table"
    SECONDARY_TABLE = "secondary-table"
    INHERITANCE = "inheritance"
    REPOSITORY_TABLE = "repository-table"
    TEMPLATE_SQL = "template-sql"
    MANAGER_QUERY = "manager-query"
    MAPPER_STATEMENT = "mapper-statement"
    PERSISTENCE_UNIT = "persistence-unit"
    MIGRATION_TABLE = "migration-table"
    CONFIG_DATASOURCE = "config-datasource"
    JNDI_NAME = "jndi-name"
    DDL_TABLE = "ddl-table"
    MODEL_TABLE = "model-table"
    MODEL_COLUMN = "model-column"
    RAW_SQL = "raw-sql"
    ENGINE_URL = "engine-url"
    SETTINGS_DATABASE = "settings-database"


class DbMappingFinding(BaseModel):
    """One declared database touchpoint. Names only, never values."""

    model_config = ConfigDict(frozen=True)

    kind: DbMappingKind = Field(description="Framework signal that produced this.")
    table: str = Field(default="", description="Table name as declared, empty when unknown.")
    column: str = Field(default="", description="Column name as declared, empty when unmapped.")
    schema_name: str = Field(
        default="", description="Owning schema as declared, empty when absent."
    )
    catalog: str = Field(
        default="", description="Catalog naming the datasource, empty when absent."
    )
    referenced_table: str = Field(
        default="", description="Association or join target table, empty when none."
    )
    referenced_column: str = Field(
        default="", description="Association target column, empty when default."
    )
    declared_type: str = Field(
        default="", description="Declared field type as written, empty when unmapped."
    )
    strategy: str = Field(
        default="", description="Inheritance or naming strategy marker, empty when none."
    )
    symbol: str = Field(default="", description="Declaring class, interface, or function.")
    path: str = Field(min_length=1, description="Repo-relative source file.")
    line: int | None = Field(default=None, ge=1, description="1-based line, when known.")


class CodeMappingDocument(BaseModel):
    """One ORM mapping descriptor. Owned by the mapping-extract port."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative descriptor file.")
    text: str = Field(default="", description="Full descriptor text.")


class DbTouchpointProposal(BaseModel):
    """Review-ready database section for one checkout. Advisory only."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(min_length=1, description="Checkout anchor scanned.")
    datasource_kinds: tuple[str, ...] = Field(default=(), description="Detected kinds, sorted.")
    datasource_keys: tuple[str, ...] = Field(default=(), description="Keys that fired, sorted.")
    owned_tables: tuple[str, ...] = Field(default=(), description="Declared tables, sorted.")
    candidate_terms: tuple[str, ...] = Field(default=(), description="Table plus column names.")
    unknown_tables: tuple[str, ...] = Field(default=(), description="Explicit gaps, sorted.")
    findings: tuple[DbMappingFinding, ...] = Field(default=(), description="Findings proposed.")

    def is_empty(self) -> bool:
        """True when the checkout declares nothing database-shaped. Scanned-clean."""
        return not (
            self.datasource_kinds
            or self.datasource_keys
            or self.owned_tables
            or self.candidate_terms
            or self.unknown_tables
            or self.findings
        )


@traced("code_intel.db_mapping.proposal")
@timed("code_intel.db_mapping.proposal")
def build_proposal(
    repo_root: str,
    findings: Sequence[DbMappingFinding] = (),
    datasource_kinds: Sequence[str] = (),
    datasource_keys: Sequence[str] = (),
    ddl_tables: Sequence[str] = (),
    operation_tables: Sequence[str] = (),
    unknown_tables: Sequence[str] = (),
) -> DbTouchpointProposal:
    """Fold mapping findings plus table sources into one sorted proposal.

    Findings with an empty table contribute nothing to owned tables or
    candidate terms; the caller lists them in unknown_tables so gaps stay
    explicit. Everything out is sorted and deduped for determinism.
    """
    logger.debug(
        "proposal build requested repo_root=%s findings=%d",
        repo_root,
        len(findings),
    )
    if not repo_root.strip():
        raise ValueError("repo_root must be non-blank")
    declared = sorted({finding.table for finding in findings if finding.table})
    terms = sorted(
        {finding.table for finding in findings if finding.table}
        | {finding.column for finding in findings if finding.column}
    )
    proposal = DbTouchpointProposal(
        repo_root=repo_root,
        datasource_kinds=tuple(sorted(set(datasource_kinds))),
        datasource_keys=tuple(sorted(set(datasource_keys))),
        owned_tables=tuple(sorted(set(declared) | set(ddl_tables) | set(operation_tables))),
        candidate_terms=tuple(terms),
        unknown_tables=tuple(sorted(set(unknown_tables))),
        findings=tuple(findings),
    )
    logger.info(
        "proposal built repo_root=%s owned=%s unknown=%s",
        repo_root,
        bounded(proposal.owned_tables),
        bounded(proposal.unknown_tables),
    )
    return proposal


__all__ = [
    "CodeMappingDocument",
    "DbMappingFinding",
    "DbMappingKind",
    "DbTouchpointProposal",
    "build_proposal",
]
