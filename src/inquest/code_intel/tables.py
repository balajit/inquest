"""Static DDL catalog and code-to-table linking.

Parses ``CREATE TABLE`` statements checked into the repo into ``TableSchema``
records, then validates code-to-table operations against that catalog. A link
is confirmed when its table resolves in the catalog; anything else lands in
``unlinked_tables``. Catalog absence never rewrites the operation — the SQL
fact stands, only the table is unknown — so absence stays distinguishable
from a missed parse.

Covered, with reasons:
- quoted identifiers (double quotes, backticks, brackets) and ``IF NOT EXISTS``.
- schema-qualified ``CREATE TABLE`` and ``ALTER TABLE``: the owner lands on
  ``TableRef.schema_name`` and same-name tables in different schemas stay
  distinct entries; foreign-key targets keep their dotted form.
- column and table-level primary keys; inline and table-level foreign keys;
  ``ALTER TABLE ... ADD FOREIGN KEY`` and ``ADD COLUMN`` for migration files.
- statement splitting and comment stripping aware of string literals, so a
  semicolon or comma inside ``DEFAULT 'a,b'`` never splits a definition.
- qualified matching everywhere: a qualified ref pins (schema, name)
  case-insensitively; a bare ref resolves only when unambiguous, otherwise it
  stays unlinked and ranking ignores it — never a first-hit guess.

Skipped, with reasons:
- indexes, checks, triggers, and views: no ``TableSchema`` field needs them.
- duplicate table definitions merge column-first-wins; the catalog describes
  shape, not migration order.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.capabilities import CapabilityDescriptor
from inquest.code_intel.catalog import match_table, split_table_name, split_table_ref
from inquest.code_intel.model import (
    ColumnSchema,
    DbOperationRef,
    ForeignKeyRef,
    RevisionScope,
    TableRef,
    TableSchema,
)
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_CREATE_TABLE = re.compile(
    r"^\s*CREATE\s+(?:TEMP(?:ORARY)?\s+|GLOBAL\s+TEMPORARY\s+|UNLOGGED\s+)?TABLE\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>.+?)\s*\(",
    re.IGNORECASE | re.DOTALL,
)
_ALTER_TABLE = re.compile(
    r"^\s*ALTER\s+TABLE\s+(?P<name>\S+)\s+(?P<rest>.*)$", re.IGNORECASE | re.DOTALL
)
_CONSTRAINT_LEAD = re.compile(r"^\s*CONSTRAINT\s+\S+\s+(?P<rest>.*)$", re.IGNORECASE | re.DOTALL)
_TABLE_PK = re.compile(r"^\s*PRIMARY\s+KEY\s*\((?P<cols>[^)]*)\)\s*$", re.IGNORECASE | re.DOTALL)
_TABLE_FK = re.compile(
    r"^\s*FOREIGN\s+KEY\s*\((?P<cols>[^)]*)\)\s*REFERENCES\s*(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_IDENT = r"(?:[A-Za-z_][\w$]*|\"[^\"]*\"|`[^`]*`|\[[^\]]*\])"
_DOTTED = _IDENT + r"(?:\s*\.\s*" + _IDENT + r")*"
_INLINE_REF = re.compile(
    r"\bREFERENCES\s*(?P<table>" + _DOTTED + r")\s*(?:\((?P<cols>[^)]*)\))?",
    re.IGNORECASE,
)
_TYPE_TAIL = re.compile(
    r"\b(?:NOT\s+NULL|NULL|PRIMARY\s+KEY|REFERENCES|UNIQUE|CHECK\s*\(|DEFAULT|"
    r"COLLATE|GENERATED|AUTO_INCREMENT|AUTOINCREMENT)\b",
    re.IGNORECASE,
)

_QUOTE_CHARS = "\"'`"


def _strip_identifier(raw: str) -> str:
    """Unquote one identifier and trim whitespace."""
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] in _QUOTE_CHARS and cleaned[-1] == cleaned[0]:
        return cleaned[1:-1]
    if cleaned.startswith("[") and cleaned.endswith("]"):
        return cleaned[1:-1]
    return cleaned


def _dotted_name(raw: str) -> str:
    """Full dotted name with every segment unquoted. Schema identity survives."""
    return ".".join(_strip_identifier(part) for part in raw.split("."))


def _strip_comments(text: str) -> str:
    """Remove line and block comments outside string literals."""
    out: list[str] = []
    index = 0
    quote: str | None = None
    bracket = False
    while index < len(text):
        char = text[index]
        two = text[index : index + 2]
        if quote is not None:
            out.append(char)
            if char == quote:
                if text[index + 1 : index + 2] == quote:
                    out.append(quote)
                    index += 1
                else:
                    quote = None
            index += 1
            continue
        if bracket:
            out.append(char)
            if char == "]":
                bracket = False
            index += 1
            continue
        if char in ("'", '"', "`"):
            quote = char
            out.append(char)
            index += 1
            continue
        if char == "[":
            bracket = True
            out.append(char)
            index += 1
            continue
        if two == "--":
            end = text.find("\n", index)
            index = len(text) if end == -1 else end
            continue
        if two == "/*":
            end = text.find("*/", index + 2)
            index = len(text) if end == -1 else end + 2
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _split_statements(text: str) -> list[str]:
    """Split on semicolons outside literals and parentheses."""
    statements: list[str] = []
    depth = 0
    quote: str | None = None
    bracket = False
    current: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if quote is not None:
            current.append(char)
            if char == quote:
                if text[index + 1 : index + 2] == quote:
                    current.append(quote)
                    index += 1
                else:
                    quote = None
            index += 1
            continue
        if bracket:
            current.append(char)
            if char == "]":
                bracket = False
            index += 1
            continue
        if char in ("'", '"', "`"):
            quote = char
            current.append(char)
        elif char == "[":
            bracket = True
            current.append(char)
        elif char == "(":
            depth += 1
            current.append(char)
        elif char == ")":
            depth = max(0, depth - 1)
            current.append(char)
        elif char == ";" and depth == 0:
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current = []
        else:
            current.append(char)
        index += 1
    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


def _split_definitions(body: str) -> list[str]:
    """Split a parenthesized column list on top-level commas."""
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    current: list[str] = []
    for index, char in enumerate(body):
        if quote is not None:
            current.append(char)
            if char == quote:
                nxt = body[index + 1 : index + 2]
                if nxt == quote:
                    current.append(nxt)
                else:
                    quote = None
            continue
        if char in ("'", '"', "`"):
            quote = char
            current.append(char)
        elif char == "(":
            depth += 1
            current.append(char)
        elif char == ")":
            depth = max(0, depth - 1)
            current.append(char)
        elif char == "," and depth == 0:
            part = "".join(current).strip()
            if part:
                parts.append(part)
            current = []
        else:
            current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _column_list(raw: str) -> tuple[str, ...]:
    """Split a parenthesized column list, unquoting each name."""
    return tuple(_strip_identifier(part) for part in raw.split(",") if part.strip())


def _parse_column(definition: str) -> tuple[ColumnSchema, bool, ForeignKeyRef | None]:
    """Parse one column definition into its schema, PK flag, and inline FK."""
    head, _, rest = definition.partition(" ")
    name = _strip_identifier(head.strip())
    tail = rest.strip()
    type_match = _TYPE_TAIL.search(tail)
    data_type = tail[: type_match.start()].strip() if type_match else tail
    data_type = re.sub(r"\s+", " ", data_type) or "TEXT"
    upper = tail.upper()
    nullable = "NOT NULL" not in upper and "PRIMARY KEY" not in upper
    is_pk = "PRIMARY KEY" in upper
    foreign: ForeignKeyRef | None = None
    ref_match = _INLINE_REF.search(tail)
    if ref_match is not None:
        parent = _dotted_name(ref_match.group("table"))
        columns = _column_list(ref_match.group("cols") or "")
        foreign = ForeignKeyRef(columns=(name,), ref_table=parent, ref_columns=columns)
    return ColumnSchema(name=name, data_type=data_type, nullable=nullable), is_pk, foreign


def _table_key(schema_name: str | None, table: str) -> tuple[str, str]:
    """Case-insensitive (schema, name) identity. One definition per pair."""
    return ((schema_name or "").casefold(), table.casefold())


def _merge_column(schema: TableSchema, column: ColumnSchema) -> TableSchema:
    """Add a column unless the name already merged. First definition wins."""
    if any(existing.name == column.name for existing in schema.columns):
        return schema
    return schema.model_copy(update={"columns": (*schema.columns, column)})


def _merge_key(schema: TableSchema, key: tuple[str, ...]) -> TableSchema:
    """Set the primary key when none merged yet."""
    if schema.primary_key or not key:
        return schema
    return schema.model_copy(update={"primary_key": key})


def _merge_foreign(schema: TableSchema, foreign: ForeignKeyRef) -> TableSchema:
    """Append a foreign key unless an identical one already merged."""
    if foreign in schema.foreign_keys:
        return schema
    return schema.model_copy(update={"foreign_keys": (*schema.foreign_keys, foreign)})


def _parse_create(
    statement: str, tables: dict[tuple[str, str], TableSchema], datasource_id: str
) -> None:
    """Fold one CREATE TABLE statement into the catalog, merging repeats."""
    match = _CREATE_TABLE.match(statement)
    if match is None:
        return
    raw_name = match.group("name").strip()
    if not raw_name or "(" in raw_name:
        return
    schema_name, table = split_table_name(raw_name)
    key = _table_key(schema_name, table)
    body_start = match.end() - 1
    depth = 0
    end = body_start
    for index in range(body_start, len(statement)):
        if statement[index] == "(":
            depth += 1
        elif statement[index] == ")":
            depth -= 1
            if depth == 0:
                end = index
                break
    body = statement[body_start + 1 : end]
    schema = tables.get(
        key,
        TableSchema(
            table_ref=TableRef(
                datasource_id=datasource_id,
                schema_name=schema_name,
                table_name=table,
            ),
            columns=(),
            primary_key=(),
            foreign_keys=(),
        ),
    )
    for definition in _split_definitions(body):
        constrained = _CONSTRAINT_LEAD.match(definition)
        text = constrained.group("rest").strip() if constrained else definition.strip()
        pk_match = _TABLE_PK.match(text)
        if pk_match is not None:
            schema = _merge_key(schema, _column_list(pk_match.group("cols")))
            continue
        fk_match = _TABLE_FK.match(text)
        if fk_match is not None:
            ref_match = _INLINE_REF.search(fk_match.group(0))
            parent = ref_match.group("table") if ref_match else ""
            columns = ref_match.group("cols") or "" if ref_match else ""
            schema = _merge_foreign(
                schema,
                ForeignKeyRef(
                    columns=_column_list(fk_match.group("cols")),
                    ref_table=_dotted_name(parent),
                    ref_columns=_column_list(columns),
                ),
            )
            continue
        column, is_pk, foreign = _parse_column(definition)
        schema = _merge_column(schema, column)
        if is_pk:
            schema = _merge_key(schema, (column.name,))
        if foreign is not None:
            schema = _merge_foreign(schema, foreign)
    tables[key] = schema


def _parse_alter(
    statement: str, tables: dict[tuple[str, str], TableSchema], datasource_id: str
) -> None:
    """Fold ADD FOREIGN KEY and ADD COLUMN clauses into the catalog."""
    match = _ALTER_TABLE.match(statement)
    if match is None:
        return
    schema_name, table = split_table_name(match.group("name"))
    key = _table_key(schema_name, table)
    rest = match.group("rest").strip()
    if not re.match(r"^ADD\s+", rest, re.IGNORECASE):
        return
    body = re.sub(r"^ADD\s+(?:CONSTRAINT\s+\S+\s+)?", "", rest, flags=re.IGNORECASE)
    body = re.sub(r"^COLUMN\s+", "", body, flags=re.IGNORECASE)
    schema = tables.get(
        key,
        TableSchema(
            table_ref=TableRef(
                datasource_id=datasource_id,
                schema_name=schema_name,
                table_name=table,
            ),
            columns=(),
            primary_key=(),
            foreign_keys=(),
        ),
    )
    fk_match = _TABLE_FK.match(body)
    if fk_match is not None:
        ref_match = _INLINE_REF.search(fk_match.group(0))
        parent = ref_match.group("table") if ref_match else ""
        columns = ref_match.group("cols") or "" if ref_match else ""
        schema = _merge_foreign(
            schema,
            ForeignKeyRef(
                columns=_column_list(fk_match.group("cols")),
                ref_table=_dotted_name(parent),
                ref_columns=_column_list(columns),
            ),
        )
        tables[key] = schema
        return
    pk_match = _TABLE_PK.match(body)
    if pk_match is not None:
        schema = _merge_key(schema, _column_list(pk_match.group("cols")))
        tables[key] = schema
        return
    if not body:
        return
    column, is_pk, foreign = _parse_column(body)
    schema = _merge_column(schema, column)
    if is_pk:
        schema = _merge_key(schema, (column.name,))
    if foreign is not None:
        schema = _merge_foreign(schema, foreign)
    tables[key] = schema


def _parse_into(text: str, tables: dict[tuple[str, str], TableSchema], datasource_id: str) -> None:
    """Fold one DDL text into a shared catalog, merging repeat definitions."""
    cleaned = _strip_comments(text)
    for statement in _split_statements(cleaned):
        if re.match(r"^\s*CREATE\s+", statement, re.IGNORECASE):
            _parse_create(statement, tables, datasource_id)
        elif re.match(r"^\s*ALTER\s+TABLE\s+", statement, re.IGNORECASE):
            _parse_alter(statement, tables, datasource_id)


def parse_ddl(text: str, datasource_id: str = "default") -> list[TableSchema]:
    """Parse DDL text into table schemas, in first-definition order."""
    logger.debug("ddl parse requested text_chars=%d datasource_id=%s", len(text), datasource_id)
    tables: dict[tuple[str, str], TableSchema] = {}
    _parse_into(text, tables, datasource_id)
    return list(tables.values())


def _plain_dotted(name: str) -> str:
    """Strip quoting per dotted segment so `"order"` matches `order`."""
    return ".".join(_strip_identifier(part) for part in name.split("."))


def _match_table(tables: list[TableSchema], reference: TableRef | str) -> TableSchema | None:
    """Match one ref with the shared catalog semantics.

    A qualified ref pins (schema, name) with fallback to an unambiguous bare
    resolution; a bare ref resolves only when unambiguous. Quoting is ignored
    throughout. None means unlinked, never a guess.
    """
    if isinstance(reference, TableRef):
        wanted_schema, wanted_name = split_table_ref(reference)
    else:
        wanted_schema, wanted_name = split_table_name(_plain_dotted(reference))
    return match_table(tables, wanted_schema, wanted_name)


class CodeDdlDocument(BaseModel):
    """One DDL source file. Owned by the table-link port."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full DDL text.")


class DdlLimitation(BaseModel):
    """One bounded DDL operation that was not applied."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="DDL source path.")
    operation: str = Field(min_length=1, description="Observed SQL operation.")
    reason: str = Field(min_length=1, description="Why the operation was not applied.")


class CodeTableLinkRequest(BaseModel):
    """Link code-to-table operations against a static DDL catalog."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope = Field(description="Pinned checkout being linked.")
    ddl_documents: list[CodeDdlDocument] = Field(default_factory=list)
    operations: list[DbOperationRef] = Field(default_factory=list)
    datasource_id: str = Field(
        default="default", min_length=1, description="Datasource owning catalog tables."
    )
    bindings: list[TableSchema] = Field(
        default_factory=list,
        description="Synthesized mapping hubs merged under DDL precedence.",
    )


class CodeTableLinkResult(BaseModel):
    """Catalog plus split operations. Absence never rewrites the operation."""

    model_config = ConfigDict(frozen=True)

    tables: list[TableSchema] = Field(default_factory=list)
    linked: list[DbOperationRef] = Field(default_factory=list)
    unlinked_tables: list[str] = Field(default_factory=list)
    limitations: list[DdlLimitation] = Field(default_factory=list)


@runtime_checkable
class CodeTableLinkPort(Protocol):
    """Build a static DDL catalog and split operations against it."""

    def link(self, request: CodeTableLinkRequest) -> CodeTableLinkResult:
        """Return the catalog with linked operations and unknown tables."""
        ...


class CodeHubScore(BaseModel):
    """One ranked table. Code witness only; liveness needs runtime rows."""

    model_config = ConfigDict(frozen=True)

    table: TableRef = Field(description="Ranked table identity.")
    score: float = Field(description="fan_in + 0.5 * fan_out, halved for link tables.")
    fan_in: int = Field(description="Code operations plus inbound foreign keys.")
    fan_out: int = Field(description="Outbound foreign keys.")
    is_link_table: bool = Field(description="Junction shape: keys only, two or more FKs.")
    dormant: bool = Field(
        default=False,
        description="Always false statically; liveness needs runtime row counts.",
    )


def is_link_table(schema: TableSchema) -> bool:
    """Junction shape: two or more FKs and every column key-involved."""
    if len(schema.foreign_keys) < 2:
        return False
    keyed = set(schema.primary_key)
    for foreign in schema.foreign_keys:
        keyed.update(foreign.columns)
    return all(column.name in keyed for column in schema.columns)


def _binding_host_key(
    catalog: dict[tuple[str, str], TableSchema], bound: TableSchema
) -> tuple[str, str] | None:
    """DDL hub a schema-flexible binding folds into. None means a new hub.

    Same table name (case-insensitive) where either side leaves the schema
    empty or both schemas agree: the synthesized hub names the same table
    the DDL row already describes, so it merges instead of shadowing it.
    """
    wanted = bound.table_ref.table_name.casefold()
    bound_schema = bound.schema_name.casefold()
    for key, hub in catalog.items():
        if hub.table_ref.table_name.casefold() != wanted:
            continue
        hub_schema = hub.schema_name.casefold()
        if not bound_schema or not hub_schema or hub_schema == bound_schema:
            return key
    return None


def rank_hubs(tables: list[TableSchema], operations: list[DbOperationRef]) -> list[CodeHubScore]:
    """Rank catalog tables by code fan-in plus foreign-key topology.

    Score mirrors the hub formula without the row-count term, which only
    runtime evidence can supply: fan_in counts linked operations plus
    inbound foreign keys, fan_out counts outbound foreign keys, and link
    tables score half. Ties break by (schema, name) for determinism.
    """
    logger.debug(
        "hub ranking requested table_count=%d operation_count=%d",
        len(tables),
        len(operations),
    )
    inbound: dict[tuple[str, str], int] = {}
    for schema in tables:
        for foreign in schema.foreign_keys:
            parent = _match_table(tables, foreign.ref_table)
            if parent is not None:
                key = _table_key(parent.schema_name, parent.table_ref.table_name)
                inbound[key] = inbound.get(key, 0) + 1
    code_hits: dict[tuple[str, str], int] = {}
    for operation in operations:
        matched = _match_table(tables, operation.table_ref)
        if matched is not None:
            key = _table_key(matched.schema_name, matched.table_ref.table_name)
            code_hits[key] = code_hits.get(key, 0) + 1
    scored: list[CodeHubScore] = []
    for schema in tables:
        name = schema.table_ref.table_name
        key = _table_key(schema.schema_name, name)
        fan_in = code_hits.get(key, 0) + inbound.get(key, 0)
        fan_out = len(schema.foreign_keys)
        score = fan_in + 0.5 * fan_out
        link = is_link_table(schema)
        if link:
            score *= 0.5
        scored.append(
            CodeHubScore(
                table=schema.table_ref,
                score=score,
                fan_in=fan_in,
                fan_out=fan_out,
                is_link_table=link,
            )
        )
    scored.sort(
        key=lambda entry: (-entry.score, entry.table.schema_name or "", entry.table.table_name)
    )
    return scored


@traced("code.link_tables")
@timed("code.link_tables")
def link_tables(request: CodeTableLinkRequest) -> CodeTableLinkResult:
    """Parse DDL documents, merge synthesized hubs, split operations by membership."""
    logger.debug(
        "tables request received ddl_docs=%d bindings=%d operations=%d datasource_id=%s",
        len(request.ddl_documents),
        len(request.bindings),
        len(request.operations),
        request.datasource_id,
    )
    catalog: dict[tuple[str, str], TableSchema] = {}
    limitations: list[DdlLimitation] = []
    for document in request.ddl_documents:
        _parse_into(document.text, catalog, request.datasource_id)
        for statement in _split_statements(_strip_comments(document.text)):
            operation = statement.strip().split(None, 1)[0].upper() if statement.strip() else ""
            if operation and not re.match(r"^(CREATE|ALTER)\s+(TABLE)\b", statement, re.I):
                limitations.append(
                    DdlLimitation(
                        path=document.path,
                        operation=operation,
                        reason="operation is outside the bounded CREATE TABLE/ALTER TABLE subset",
                    )
                )
    for bound in request.bindings:
        key = _table_key(bound.schema_name, bound.table_ref.table_name)
        if key in catalog or _binding_host_key(catalog, bound) is not None:
            logger.debug(
                "binding hub superseded by DDL schema=%s table=%s datasource_id=%s",
                bound.schema_name,
                bound.table_ref.table_name,
                request.datasource_id,
            )
            continue
        catalog[key] = bound
    tables = list(catalog.values())
    linked_operations: list[DbOperationRef] = []
    unlinked_names: set[str] = set()
    for db_operation in request.operations:
        if _match_table(tables, db_operation.table_ref) is None:
            unlinked_names.add(db_operation.table_ref.table_name)
        else:
            linked_operations.append(db_operation)
    return CodeTableLinkResult(
        tables=tables,
        linked=linked_operations,
        unlinked_tables=sorted(unlinked_names),
        limitations=limitations,
    )


class KeyTableRank(BaseModel):
    """One ranked key table for the agent. Advisory only, never admissibility."""

    model_config = ConfigDict(frozen=True)

    table: TableRef = Field(description="Ranked table identity.")
    score: float = Field(description="Hub plus calls plus owns, row-dampened, activity-capped.")
    reasons: tuple[str, ...] = Field(default=(), description="Firing signals, e.g. hub:call.")


class TableActivity(BaseModel):
    """Folded liveness for one table, resolved by the caller.

    Plain data only — no runtime imports: the edge resolves snapshot windows
    into rates plus the last write plus the trend word, and ranking consumes
    the resolved signal. Absent rate means unknown velocity, never zero.
    """

    model_config = ConfigDict(frozen=True)

    rate_per_day: float | None = Field(
        default=None, description="Newest known rows/day; None when never sampled."
    )
    last_write: datetime | None = Field(
        default=None, description="Newest sample timestamp; None when never sampled."
    )
    trend: Literal["", "reload-suspected", "churn", "zeroed"] = Field(
        default="",
        description="Folded trend word; empty means no trend.",
    )


_ACTIVITY_SCORE_CAP = 2.0
"""Ceiling for the combined activity bonus, matching the owns-seed magnitude."""


def _format_rate(rate: float) -> str:
    """Human rate: 1200 reads 1.2k, small rates keep two decimals."""
    if rate >= 1000:
        return f"{rate / 1000.0:.1f}k"
    if rate >= 1:
        return f"{rate:.0f}"
    return f"{rate:.2f}"


def _format_age(age_s: float) -> str:
    """Human age: 300 reads 5m, 7200 reads 2h, 259200 reads 3d."""
    if age_s < 3600:
        return f"{age_s / 60.0:.0f}m"
    if age_s < 86400:
        return f"{age_s / 3600.0:.0f}h"
    return f"{age_s / 86400.0:.0f}d"


def rank_key_tables(
    tables: list[TableSchema],
    operations: list[DbOperationRef],
    owns: tuple[str, ...] = (),
    row_counts: dict[str, int] | None = None,
    activity: dict[str, TableActivity] | None = None,
    at: datetime | None = None,
) -> list[KeyTableRank]:
    """Rank key tables for the agent from hub shape plus profile owns.

    Score is code fan-in plus inbound foreign keys plus an owns seed, with
    outbound keys at half weight; link tables halve again. Tables the live
    database reports as empty drop to half score but stay in the list: a
    zero-row table still counts as a reference. Activity is advisory and
    capped: growth plus freshness add at most the owns-seed magnitude, so
    hotness promotes without dethroning structural hubs. Ties break by
    (schema, name).
    """
    logger.debug(
        "key-table ranking requested table_count=%d operation_count=%d owns=%d",
        len(tables),
        len(operations),
        len(owns),
    )
    inbound: dict[tuple[str, str], int] = {}
    for schema in tables:
        for foreign in schema.foreign_keys:
            parent = _match_table(tables, foreign.ref_table)
            if parent is not None:
                key = _table_key(parent.schema_name, parent.table_ref.table_name)
                inbound[key] = inbound.get(key, 0) + 1
    code_hits: dict[tuple[str, str], int] = {}
    for operation in operations:
        matched = _match_table(tables, operation.table_ref)
        if matched is not None:
            key = _table_key(matched.schema_name, matched.table_ref.table_name)
            code_hits[key] = code_hits.get(key, 0) + 1
    owned = {name.casefold() for name in owns}
    counts = row_counts or {}
    signals = activity or {}
    live_rates = [
        signal.rate_per_day
        for signal in signals.values()
        if signal.rate_per_day is not None and signal.rate_per_day > 0
    ]
    max_rate = max(live_rates, default=0.0)
    ranked: list[KeyTableRank] = []
    for schema in tables:
        name = schema.table_ref.table_name
        key = _table_key(schema.schema_name, name)
        reasons: list[str] = []
        fan_in = code_hits.get(key, 0) + inbound.get(key, 0)
        if code_hits.get(key, 0):
            reasons.append(f"call:{code_hits[key]}")
        if inbound.get(key, 0):
            reasons.append(f"hub:{inbound[key]}")
        qualified_name = f"{schema.schema_name}.{name}" if schema.schema_name else name
        seed = 2.0 if name.casefold() in owned or qualified_name.casefold() in owned else 0.0
        if seed:
            reasons.append("owns")
        score = fan_in + 0.5 * len(schema.foreign_keys) + seed
        link = is_link_table(schema)
        if link:
            score *= 0.5
            reasons.append("link-table")
        count = counts.get(qualified_name.casefold(), counts.get(name.casefold()))
        if count == 0:
            score *= 0.5
            reasons.append("zero-rows")
        signal = signals.get(qualified_name.casefold(), signals.get(name.casefold()))
        growth = 0.0
        fresh = 0.0
        if signal is not None:
            rate = signal.rate_per_day
            if rate is not None and rate > 0 and max_rate > 0:
                growth = _ACTIVITY_SCORE_CAP * rate / max_rate
                reasons.append(f"write:+{_format_rate(rate)}/d")
            last_write = signal.last_write
            if (
                last_write is not None
                and at is not None
                and last_write.tzinfo is not None
                and at.tzinfo is not None
            ):
                age_s = (at - last_write).total_seconds()
                if 0 <= age_s < 86400:
                    fresh = 0.5
                    reasons.append(f"written:{_format_age(age_s)}-ago")
            if signal.trend == "reload-suspected":
                reasons.append("reload-suspected")
            elif signal.trend == "churn":
                reasons.append("churn")
            elif signal.trend == "zeroed":
                reasons.append("zeroed")
        score += min(_ACTIVITY_SCORE_CAP, growth + fresh)
        ranked.append(KeyTableRank(table=schema.table_ref, score=score, reasons=tuple(reasons)))
    ranked.sort(
        key=lambda entry: (-entry.score, entry.table.schema_name or "", entry.table.table_name)
    )
    return ranked


class CodeTableLinkService:
    """Table-link port implementation. Parsing and linking are in-memory."""

    @traced("code.tables.link")
    @timed("code.tables.link")
    def link(self, request: CodeTableLinkRequest) -> CodeTableLinkResult:
        """Build the catalog, then split operations. Pure function of inputs."""
        result = link_tables(request)
        if result.unlinked_tables:
            logger.warning(
                "operations unlinked names=%s datasource_id=%s",
                bounded(result.unlinked_tables),
                request.datasource_id,
            )
        logger.info(
            "tables linked datasource_id=%s tables=%d linked=%d unlinked=%d",
            request.datasource_id,
            len(result.tables),
            len(result.linked),
            len(result.unlinked_tables),
        )
        return result


__all__ = [
    "CodeDdlDocument",
    "DdlLimitation",
    "CodeHubScore",
    "CodeTableLinkPort",
    "CodeTableLinkRequest",
    "CodeTableLinkResult",
    "CodeTableLinkService",
    "KeyTableRank",
    "SUPPORTS",
    "TableActivity",
    "is_link_table",
    "link_tables",
    "parse_ddl",
    "rank_hubs",
    "rank_key_tables",
]


SUPPORTS = CapabilityDescriptor(
    ddl_dialects=("generic-create-table",),
    kinds=("table", "column", "foreign-key"),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
