"""Shared value types for C05. Ports use these; none are shared across ports."""

from __future__ import annotations

import hashlib
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class RevisionScope(BaseModel):
    """Pinned checkout a question is asked against. Doubles as the cache pin."""

    model_config = ConfigDict(frozen=True)

    repo_ref: str = Field(min_length=1, description="Checkout identity.")
    revision: str = Field(min_length=1, description="Pinned commit or revision.")
    root: str | None = Field(default=None, description="Optional path confinement.")


class SymbolKind(StrEnum):
    """Closed symbol vocabulary. Tree-sitter symbol extraction maps into this."""

    CLASS = "class"
    INTERFACE = "interface"
    ENUM = "enum"
    FUNCTION = "function"
    METHOD = "method"
    FIELD = "field"
    VARIABLE = "variable"
    IMPORT = "import"
    OTHER = "other"


class SymbolRef(BaseModel):
    """Stable identity for one code symbol. Survives line drift via content_key."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope = Field(description="Pinned checkout owning the symbol.")
    qualified_name: str = Field(min_length=1, description="E.g. com.foo.Bar#method.")
    content_key: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="SHA-256 of the symbol's normalized bytes."
    )


def content_key_for(source: str | bytes) -> str:
    """Hash one symbol's own span. CRLF and BOM normalize; nothing else changes."""
    if isinstance(source, str):
        raw = source.encode("utf-8")
    else:
        raw = source
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    normalized = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(normalized).hexdigest()


class CodeSymbol(BaseModel):
    """One parsed symbol. Populated by parsing; shape defined here."""

    model_config = ConfigDict(frozen=True)

    ref: SymbolRef = Field(description="Stable identity.")
    path: str = Field(min_length=1, description="Repo-relative file path.")
    name: str = Field(min_length=1, description="Bare symbol name.")
    kind: SymbolKind = Field(description="Closed kind.")
    start_line: int = Field(ge=1, description="First line, 1-indexed.")
    end_line: int = Field(ge=1, description="Last line, 1-indexed.")


class CodeHit(BaseModel):
    """One search hit. symbol_ref is None for non-symbol matches."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    line: int = Field(ge=1, description="Hit line, 1-indexed.")
    end_line: int | None = Field(default=None, description="Span end when known.")
    node_kind: str = Field(description="Parser node kind: def, class, call, string...")
    role_file: str = Field(default="", description="test, schema, config, log, or empty.")
    snippet: str = Field(description="Matched text excerpt.")
    score: float | None = Field(default=None, description="Present on ranked hits only.")
    symbol_ref: SymbolRef | None = Field(default=None, description="Set for symbol hits.")


class OutcomeStatus(StrEnum):
    """Named resolution outcomes. Absence is UNRESOLVED, never an empty list."""

    RESOLVED = "RESOLVED"
    PARTIAL = "PARTIAL"
    UNRESOLVED = "UNRESOLVED"


class TableRef(BaseModel):
    """One table in one datasource. Concrete identity, no content hash."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    schema_name: str | None = Field(
        default=None, description="Database schema or owner when the source reports one."
    )
    table_name: str = Field(min_length=1, description="Table name.")


class DbOperation(StrEnum):
    """Closed operation vocabulary for static SQL detection."""

    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"


class DbOperationRef(BaseModel):
    """One static code-to-table edge with its certainty attached."""

    model_config = ConfigDict(frozen=True)

    symbol_ref: SymbolRef = Field(description="The code doing the operation.")
    table_ref: TableRef = Field(description="The table touched.")
    operation: DbOperation = Field(description="Statement kind.")
    confidence: OutcomeStatus = Field(description="Static-only certainty.")


class ColumnSchema(BaseModel):
    """One column of a statically parsed table."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Column name.")
    data_type: str = Field(min_length=1, description="Declared type as written.")
    nullable: bool = Field(default=True, description="Nullability when declared.")


class ForeignKeyRef(BaseModel):
    """One foreign-key edge. Empty tuples mean none declared."""

    model_config = ConfigDict(frozen=True)

    columns: tuple[str, ...] = Field(default=(), description="Local columns.")
    ref_table: str = Field(min_length=1, description="Referenced table.")
    ref_columns: tuple[str, ...] = Field(default=(), description="Referenced columns.")


class TableSchema(BaseModel):
    """Static DDL shape of one table. Populated by table linking; shape defined here."""

    model_config = ConfigDict(frozen=True)

    table_ref: TableRef = Field(description="Identity.")
    columns: tuple[ColumnSchema, ...] = Field(default=(), description="Declared columns.")
    primary_key: tuple[str, ...] = Field(default=(), description="Key columns.")
    foreign_keys: tuple[ForeignKeyRef, ...] = Field(default=(), description="Outbound edges.")

    @property
    def schema_name(self) -> str:
        """Database schema or owner, empty when the source reports none."""
        return self.table_ref.schema_name or ""
