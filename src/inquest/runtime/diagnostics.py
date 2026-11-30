"""Diagnostic SQL planning. Catalog in, parameterized queries out. No I/O.

The service resolves the table/column/relation map itself (catalog snapshot
first, static DDL fallback) — callers pass references and terms, never table
shapes. SQL text is built with SQLAlchemy Core from allowlisted identifiers;
every value rides a bound parameter. Nothing here touches a network socket.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.dialects import sqlite

from inquest.code_intel.catalog import grant_resource_forms
from inquest.code_intel.facts import CodeFactsPort
from inquest.code_intel.model import DbOperationRef, RevisionScope, TableRef, TableSchema
from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.grants import GrantPort
from inquest.runtime.checkout import CheckoutCorpus
from inquest.runtime.config import DiagnosticQueryConfig
from inquest.runtime.db import DatabaseCatalogPort, DatasourceRef
from inquest.runtime.mcp import McpQueryPort, execute_with_retry

if TYPE_CHECKING:
    from inquest.runtime.querybank import QueryBankPort

if TYPE_CHECKING:
    from inquest.runtime.querybank import QueryBankPort

logger = get_logger(__name__)

_PLACEHOLDER_DIALECT = sqlite.dialect(paramstyle="qmark")


class PlanReason(StrEnum):
    """Closed planning vocabulary. Every planned query names why it exists."""

    PK_LOOKUP = "pk_lookup"
    FK_JOIN = "fk_join"
    RECENCY = "recency"
    EXISTENCE = "existence"
    WINDOW = "window"
    MAX_EFFECTIVE = "max_effective"
    MAX_LEVEL = "max_level"


class PlannedFilter(BaseModel):
    """One bound predicate. Tuple values only ride in/between, never scalars."""

    model_config = ConfigDict(frozen=True)

    column: str = Field(min_length=1, description="Allowlisted column name.")
    op: Literal["eq", "gte", "lte", "gt", "lt", "in", "between"] = Field(
        default="eq", description="Comparison shape; in/between take tuples."
    )
    value: str | int | float | bool | None | tuple[str | int | float | bool, ...] = Field(
        description="Bound value; tuple only with in/between."
    )

    @model_validator(mode="after")
    def _check_shape(self) -> PlannedFilter:
        """Pair multi-value ops with non-empty tuples, scalars with scalars."""
        multi = isinstance(self.value, tuple)
        if self.op in ("in", "between") and (not multi or not self.value):
            raise ValueError(f"op {self.op} requires a non-empty tuple value")
        if self.op not in ("in", "between") and multi:
            raise ValueError(f"op {self.op} takes a scalar value, not a tuple")
        return self


class PlannedJoin(BaseModel):
    """One inner join along a foreign-key edge. Both sides allowlisted."""

    model_config = ConfigDict(frozen=True)

    table: str = Field(min_length=1, description="Joined table name.")
    left_column: str = Field(min_length=1, description="Base-table column.")
    right_column: str = Field(min_length=1, description="Joined-table column.")


class PlannedQuery(BaseModel):
    """One diagnostic question as structure. Text is derived, never stored raw."""

    model_config = ConfigDict(frozen=True)

    kind: PlanReason = Field(description="Why this query was planned.")
    table: str = Field(min_length=1, description="Base table, allowlisted.")
    columns: tuple[str, ...] = Field(description="Projected columns, allowlisted.")
    joins: tuple[PlannedJoin, ...] = Field(default=(), description="FK edges to follow.")
    filters: tuple[PlannedFilter, ...] = Field(default=(), description="Bound predicates.")
    order_by: tuple[str, ...] = Field(default=(), description="Allowlisted order columns.")
    order_desc: bool = Field(default=False, description="Descending when true.")
    limit: int = Field(default=100, ge=1, description="Row ceiling for this query.")

    @property
    def params(self) -> tuple[str | int | float | bool | None, ...]:
        """Bound values in filter order, tuples flattened. Never logged, never stored."""
        flattened: list[str | int | float | bool | None] = []
        for filtr in self.filters:
            if isinstance(filtr.value, tuple):
                flattened.extend(filtr.value)
            else:
                flattened.append(filtr.value)
        return tuple(flattened)

    @property
    def tables(self) -> tuple[str, ...]:
        """Every table this query touches, base first."""
        return (self.table, *(join.table for join in self.joins))


class VerbatimQuery(BaseModel):
    """Exact SQL text as captured (e.g. a log-printed statement). Validated, never rewritten."""

    model_config = ConfigDict(frozen=True)

    sql: str = Field(min_length=1, description="Complete SQL text, executed byte-for-byte.")
    tables: tuple[str, ...] = Field(description="Allowlisted tables it touches.")
    limit: int = Field(default=100, ge=1, description="Advisory ceiling; enforced by truncation.")


class DiagnosticQuestion(BaseModel):
    """What to ask. References in, shapes resolved inside the service."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    datasource_id: str = Field(min_length=1, description="Datasource to ask.")
    query_terms: tuple[str, ...] = Field(default=(), description="Lowercase search terms.")
    touchpoints: tuple[DbOperationRef, ...] = Field(
        default=(), description="Code-to-table edges with certainty."
    )
    row_limit: int = Field(default=100, ge=1, description="Row ceiling per query.")
    as_of: datetime | None = Field(
        default=None,
        description="Dormant incident timestamp. Validated in ask; no flashback yet, "
        "so any set value marks the pull partial instead of time-traveling.",
    )


class PlannedQueryError(ValueError):
    """Refused plan or invalid shape. Fails fast, never retried."""


_FORBIDDEN_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "CREATE",
        "ALTER",
        "TRUNCATE",
        "GRANT",
        "REVOKE",
        "COPY",
        "VACUUM",
        "ANALYZE",
        "EXPLAIN",
        "COMMENT",
        "CALL",
        "DO",
        "EXECUTE",
        "INTO",
        "FOR",
        "LOCK",
        "UNLISTEN",
        "NOTIFY",
        "DISCARD",
    }
)


def _strip_sql_noise(text: str) -> str:
    """Remove string literals, quoted identifiers, and comments for validation."""
    out: list[str] = []
    index = 0
    quote: str | None = None
    while index < len(text):
        char = text[index]
        two = text[index : index + 2]
        if quote is not None:
            if char == quote:
                if text[index + 1 : index + 2] == quote:
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in ("'", '"', "`"):
            quote = char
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


def validate_select_only(sql: str) -> None:
    """Refuse anything that is not exactly one SELECT/WITH statement.

    Raises PlannedQueryError on multi-statements, non-read verbs, locking
    clauses, and anything the noise-stripper cannot reduce to one read.
    """
    cleaned = _strip_sql_noise(sql).strip().rstrip(";").strip()
    if not cleaned:
        raise PlannedQueryError("empty SQL")
    if ";" in cleaned:
        raise PlannedQueryError("multi-statement SQL refused")
    first = cleaned.split(None, 1)[0].upper() if cleaned.split(None, 1) else ""
    if first not in ("SELECT", "WITH", "VALUES", "TABLE"):
        raise PlannedQueryError(f"non-read statement refused: {first or 'empty'}")
    words = {word.strip(",()").upper() for word in cleaned.split()}
    if words & _FORBIDDEN_KEYWORDS:
        raise PlannedQueryError("disallowed keyword in read-only SQL")
    upper = f" {cleaned.upper()} "
    if " FOR UPDATE" in upper or " FOR SHARE" in upper:
        raise PlannedQueryError("locking read refused")


def _table_index(catalog: list[TableSchema]) -> dict[str, TableSchema]:
    """Catalog by bare table name, for SQL rendering only.

    Duplicate bare names collapse to the last schema: rendering never
    decides identity. Every resolution decision uses _qualified_table_index.
    """
    return {table.table_ref.table_name: table for table in catalog}


def _qualified_table_index(catalog: list[TableSchema]) -> dict[tuple[str, str], TableSchema]:
    """Catalog by (schema, name), casefolded, for every resolution decision."""
    return {
        (
            (table.table_ref.schema_name or "").casefold(),
            table.table_ref.table_name.casefold(),
        ): table
        for table in catalog
    }


def _match_qualified_table(
    index: dict[tuple[str, str], TableSchema],
    schema_name: str | None,
    name: str,
) -> TableSchema | None:
    """Resolve a table reference against the live catalog.

    Qualified references pin their schema: a qualified miss resolves to
    nothing, never to another schema's same-named table. A bare name
    resolves only when unambiguous — zero or several same-name schemas
    mean no match, so a plan never runs against the wrong schema by
    guesswork.
    """
    schema_key = (schema_name or "").casefold()
    table_name = name
    if not schema_key and "." in name:
        schema_key, _, table_name = name.rpartition(".")
        schema_key = schema_key.casefold()
    name_key = table_name.casefold()
    if schema_key:
        return index.get((schema_key, name_key))
    bare = [schema for (owner, key), schema in index.items() if key == name_key]
    if len(bare) == 1:
        return bare[0]
    return None


def _is_numeric_term(term: str) -> bool:
    try:
        int(term)
        return True
    except ValueError:
        return False


_DATE_TERM_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?$")

_COMPARISON_PREFIXES: tuple[tuple[str, Literal["gte", "lte", "gt", "lt"]], ...] = (
    (">=", "gte"),
    ("<=", "lte"),
    (">", "gt"),
    ("<", "lt"),
)

_COLUMN_TERM_RE = re.compile(r"[A-Za-z_][\w$]*")

_DATE_TYPE_HINTS = ("date", "time", "timestamp")

_START_HINTS = ("start", "begin", "from", "efftv", "efctv", "effective", "since", "validfrom")

_END_HINTS = ("end", "ended", "expire", "expires", "expiry", "until", "to", "validto")

_LEVEL_HINTS = ("level", "lvl", "hierarchy", "depth")


def _is_date_term(term: str) -> bool:
    """ISO date or datetime terms anchor temporal plans; nothing else does."""
    return _DATE_TERM_RE.match(term) is not None


def _coerce_scalar(text: str) -> str | int:
    """Integers bind as ints so PK types line up; everything else stays text."""
    try:
        return int(text)
    except ValueError:
        return text


def _split_column(term: str) -> tuple[str | None, str]:
    """Split an explicit col:expr term; bare terms return (None, term)."""
    head, sep, tail = term.partition(":")
    if sep and tail and _COLUMN_TERM_RE.fullmatch(head):
        return head, tail
    return None, term


def _comparison_filter(column: str, expr: str) -> PlannedFilter | None:
    """Range, comparison, and list syntax over one resolved column."""
    if ".." in expr:
        low, _, high = expr.partition("..")
        if not low or not high:
            return None
        return PlannedFilter(
            column=column, op="between", value=(_coerce_scalar(low), _coerce_scalar(high))
        )
    for prefix, op in _COMPARISON_PREFIXES:
        if expr.startswith(prefix) and len(expr) > len(prefix):
            return PlannedFilter(column=column, op=op, value=_coerce_scalar(expr[len(prefix) :]))
    if "," in expr:
        values = tuple(_coerce_scalar(part) for part in expr.split(",") if part)
        if not values:
            return None
        return PlannedFilter(column=column, op="in", value=values)
    return PlannedFilter(column=column, op="eq", value=_coerce_scalar(expr))


def _columns_for(schema: TableSchema, cap: int = 12) -> tuple[str, ...]:
    """Projected columns: declared order, capped for snippet discipline."""
    return tuple(column.name for column in schema.columns[:cap]) or (schema.table_ref.table_name,)


def _table_object(name: str, columns: tuple[str, ...]) -> sa.Table:
    """Build a Core table from allowlisted names. Types are irrelevant to SELECT."""
    return sa.Table(name, sa.MetaData(), *(sa.Column(column, sa.Text) for column in columns))


def _used_columns(
    query: PlannedQuery, catalog: dict[str, TableSchema]
) -> dict[str, tuple[str, ...]]:
    """All columns each touched table needs: projected, filtered, joined, ordered."""
    needed: dict[str, set[str]] = {}
    base = catalog[query.table]
    names = set(query.columns) | {f.column for f in query.filters} | set(query.order_by)
    names |= {column.name for column in base.columns[:12]}
    needed[query.table] = names
    for join in query.joins:
        other = catalog[join.table]
        other_names = {join.right_column} | {column.name for column in other.columns[:12]}
        needed[join.table] = other_names
    return {name: tuple(sorted(values)) for name, values in needed.items()}


def build_statement(query: PlannedQuery, catalog: dict[str, TableSchema]) -> sa.Select[Any]:
    """Build a Core SELECT from structure. Identifiers come from the catalog only."""
    per_table = _used_columns(query, catalog)
    tables = {name: _table_object(name, columns) for name, columns in per_table.items()}
    base = tables[query.table]
    statement: sa.Select[Any]
    if query.kind is PlanReason.EXISTENCE:
        statement = sa.select(sa.func.count()).select_from(base)
    else:
        projected = [base.c[column] for column in query.columns if column in base.c]
        if projected:
            statement = sa.select(*projected)
        else:
            statement = sa.select(base)
    for join in query.joins:
        other = tables[join.table]
        statement = statement.join(other, base.c[join.left_column] == other.c[join.right_column])
    if query.kind is PlanReason.WINDOW:
        statement = _apply_window(statement, base, query)
    else:
        for filtr in query.filters:
            col = base.c[filtr.column]
            if filtr.op == "eq":
                statement = statement.where(col == filtr.value)
            elif filtr.op == "gte":
                statement = statement.where(col >= filtr.value)
            elif filtr.op == "lte":
                statement = statement.where(col <= filtr.value)
            elif filtr.op == "gt":
                statement = statement.where(col > filtr.value)
            elif filtr.op == "lt":
                statement = statement.where(col < filtr.value)
            elif filtr.op == "in":
                values = filtr.value if isinstance(filtr.value, tuple) else (filtr.value,)
                statement = statement.where(col.in_(values))
            elif filtr.op == "between" and isinstance(filtr.value, tuple) and len(filtr.value) == 2:
                statement = statement.where(col.between(filtr.value[0], filtr.value[1]))
            else:
                raise PlannedQueryError(f"unrenderable filter op: {filtr.op}")
    for column in query.order_by:
        if column in base.c:
            expression = base.c[column]
            statement = statement.order_by(expression.desc() if query.order_desc else expression)
    return statement.limit(query.limit)


def _apply_window(statement: sa.Select[Any], base: sa.Table, query: PlannedQuery) -> sa.Select[Any]:
    """Render the window shape: start <= t AND (end >= t OR end IS NULL).

    The two carrier filters hold the same incident-time value; the OR arm is
    structural, not a third filter, so it cannot drift from the window bounds.
    """
    if len(query.filters) != 2:
        raise PlannedQueryError("malformed window plan: expected start and end filters")
    start, end = query.filters
    value = start.value
    return statement.where(
        sa.and_(
            base.c[start.column] <= value,
            sa.or_(base.c[end.column] >= value, base.c[end.column].is_(None)),
        )
    )


def build_template(query: PlannedQuery, catalog: dict[str, TableSchema]) -> str:
    """Canonical bankable text: ? placeholders, portable across dialects."""
    return str(
        build_statement(query, catalog).compile(
            dialect=_PLACEHOLDER_DIALECT, compile_kwargs={"literal_binds": False}
        )
    )


def build_final(query: PlannedQuery, catalog: dict[str, TableSchema], dialect: str) -> str:
    """Execution text: literals rendered by SQLAlchemy for the target dialect.

    Values are rendered by the framework, never interpolated by hand. Used at
    the MCP boundary, where tools accept raw SQL strings only.
    """
    from sqlalchemy.dialects import registry

    target = registry.load("oracle" if dialect == "oracle" else "postgresql")()
    return str(
        build_statement(query, catalog).compile(
            dialect=target, compile_kwargs={"literal_binds": True}
        )
    )


def template_hash(template: str, tables: tuple[str, ...], dialect: str) -> str:
    """Stable id for a planned template. Values never enter the hash."""
    canonical = json.dumps({"sql": template, "tables": sorted(tables), "dialect": dialect})
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _dedupe_rows(rows: list[DiagnosticRow], seen: set[tuple[str, str, str]]) -> list[DiagnosticRow]:
    """Drop exact duplicates across plans. Same row plus new columns is kept.

    The key is (datasource, ref, full snippet): identical rows carry no new
    information, while a second rendering of one ref with different columns
    does and survives for the compiler to merge.
    """
    fresh: list[DiagnosticRow] = []
    for row in rows:
        key = (row.datasource_id, row.ref, row.snippet)
        if key not in seen:
            seen.add(key)
            fresh.append(row)
    return fresh


def _candidate_tables(
    terms: tuple[str, ...],
    touchpoints: tuple[DbOperationRef, ...],
    catalog: list[TableSchema],
) -> list[TableSchema]:
    """Tables worth asking about: touched-and-resolved first, then name-matched."""
    index = _qualified_table_index(catalog)
    lowered_terms = [term.lower() for term in terms if term]
    if not lowered_terms:
        return []
    date_terms = [term for term in terms if term and _is_date_term(term)]
    match_terms = list(lowered_terms)
    for term in lowered_terms:
        head, sep, _ = term.partition(":")
        if sep and head and head not in match_terms:
            match_terms.append(head)
    syntax_only = all(_has_syntax(term) or _is_date_term(term) for term in lowered_terms)
    ordered: list[TableSchema] = []
    seen: set[tuple[str, str]] = set()
    for operation in touchpoints:
        schema = _match_qualified_table(
            index, operation.table_ref.schema_name, operation.table_ref.table_name
        )
        if schema is None:
            continue
        key = (
            schema.table_ref.schema_name or "",
            schema.table_ref.table_name,
        )
        if key in seen:
            continue
        if lowered_terms and not any(
            term in schema.table_ref.table_name.lower() for term in match_terms
        ):
            if not (date_terms and _date_columns(schema)) and not syntax_only:
                continue
        seen.add(key)
        ordered.append(schema)
    lowered = match_terms
    for schema in catalog:
        name = schema.table_ref.table_name
        key = (schema.table_ref.schema_name or "", name)
        if key in seen:
            continue
        haystack = f"{name} {' '.join(column.name for column in schema.columns)}".lower()
        if any(term and term in haystack for term in lowered) or (
            date_terms and _date_columns(schema)
        ):
            seen.add(key)
            ordered.append(schema)
    return ordered


def _filters_for(schema: TableSchema, terms: tuple[str, ...]) -> list[PlannedFilter]:
    """Bind plain numerics (legacy), then col:expr and bare syntax, in term order.

    Legacy shape is preserved byte-for-byte for plain inputs: numeric terms bind
    name-matched columns else the single-column PK. Date terms never become
    filters; they anchor temporal plans at the plan level instead.
    """
    columns = [column.name for column in schema.columns]
    lowered = {column.casefold(): column for column in columns}

    def resolve_column(name: str | None, hints: list[str]) -> str | None:
        if name is not None:
            if name.casefold() in lowered:
                return lowered[name.casefold()]
            for column in columns:
                if name.lower() in column.lower():
                    return column
            return None
        for column in columns:
            if any(hint and hint in column.lower() for hint in hints):
                return column
        return None

    numeric = [term for term in terms if _is_numeric_term(term)]
    if numeric:
        plain_names = [
            term.lower()
            for term in terms
            if not _is_numeric_term(term)
            and not _is_date_term(term)
            and ":" not in term
            and not _has_syntax(term)
        ]
        column = resolve_column(None, plain_names)
        if column is not None:
            return [PlannedFilter(column=column, value=int(numeric[0]))]
        if len(schema.primary_key) == 1:
            return [PlannedFilter(column=schema.primary_key[0], value=int(numeric[0]))]
        return []
    for term in terms:
        if not term or _is_date_term(term):
            continue
        column_name, expr = _split_column(term)
        if column_name is not None:
            column = resolve_column(column_name, [])
            if column is None:
                continue
            if _has_syntax(expr):
                filtr = _comparison_filter(column, expr)
                if filtr is not None:
                    return [filtr]
                continue
            return [PlannedFilter(column=column, value=_coerce_scalar(expr))]
        if _has_syntax(term) and len(schema.primary_key) == 1:
            filtr = _comparison_filter(schema.primary_key[0], term)
            if filtr is not None:
                return [filtr]
    return []


def _has_syntax(term: str) -> bool:
    """Range, comparison, or list syntax; plain and date terms return False."""
    return (
        ".." in term
        or "," in term
        or term[:2] in (">=", "<=")
        or (len(term) > 1 and term[0] in (">", "<"))
    )


def _date_columns(schema: TableSchema) -> list[str]:
    """Date-typed columns in declared order. Types, not names, decide."""
    return [
        column.name
        for column in schema.columns
        if any(hint in column.data_type.lower() for hint in _DATE_TYPE_HINTS)
    ]


def _role_column(names: list[str], hints: tuple[str, ...]) -> str | None:
    """First column matching the hint set. Short hints match whole snake tokens
    ("sender" never matches "end", "photo" never matches "to"); longer hints
    also match anchored prefixes ("started_at" is a start, "ended_at" is an
    end) and joined compounds ("effectivedate", "asof")."""
    hint_set = set(hints)
    for name in names:
        tokens = name.casefold().split("_")
        if hint_set.intersection(tokens):
            return name
        if any(len(hint) >= 4 and token.startswith(hint) for hint in hints for token in tokens):
            return name
        joined = "".join(tokens)
        if any(len(hint) > 4 and hint in joined for hint in hints):
            return name
    return None


def _temporal_anchors(
    schema: TableSchema,
) -> tuple[str | None, str | None, str | None, str | None]:
    """(start, end, effective, level) columns by name heuristic, else Nones.

    Effective falls back to the start column, then the first date column, so a
    single effective-dated table still anchors. Level never falls back: without
    a level-like column there is no winner to pick, and the MAX_LEVEL plan is
    refused rather than guessed.
    """
    dated = _date_columns(schema)
    if not dated:
        return None, None, None, None
    start = _role_column(dated, _START_HINTS)
    end = _role_column(dated, _END_HINTS)
    effective = _role_column(dated, ("efftv", "efctv", "effective", "asof")) or start or dated[0]
    level = _role_column([column.name for column in schema.columns], _LEVEL_HINTS)
    return start, end, effective, level


def _temporal_plans(schema: TableSchema, date_term: str, row_limit: int) -> list[PlannedQuery]:
    """Window, max-effective, and max-level plans off one incident-time term.

    WINDOW fires on a start/end pair (open-ended rows included via the NULL
    arm — without it the current rows triage usually wants are excluded).
    MAX_EFFECTIVE fires on any effective anchor. MAX_LEVEL needs a level-like
    column plus the anchor; without the level column the plan does not exist.
    """
    name = schema.table_ref.table_name
    columns = _columns_for(schema)
    start, end, effective, level = _temporal_anchors(schema)
    plans: list[PlannedQuery] = []
    if start is not None and end is not None:
        plans.append(
            PlannedQuery(
                kind=PlanReason.WINDOW,
                table=name,
                columns=columns,
                filters=(
                    PlannedFilter(column=start, op="lte", value=date_term),
                    PlannedFilter(column=end, op="gte", value=date_term),
                ),
                limit=min(row_limit, 100),
            )
        )
    if effective is not None:
        plans.append(
            PlannedQuery(
                kind=PlanReason.MAX_EFFECTIVE,
                table=name,
                columns=columns,
                filters=(PlannedFilter(column=effective, op="lte", value=date_term),),
                order_by=(effective,),
                order_desc=True,
                limit=1,
            )
        )
    if level is not None and effective is not None:
        plans.append(
            PlannedQuery(
                kind=PlanReason.MAX_LEVEL,
                table=name,
                columns=columns,
                filters=(PlannedFilter(column=effective, op="lte", value=date_term),),
                order_by=(level, effective),
                order_desc=True,
                limit=1,
            )
        )
    return plans


def plan_queries(
    terms: tuple[str, ...],
    touchpoints: tuple[DbOperationRef, ...],
    catalog: list[TableSchema],
    row_limit: int = 100,
    max_queries: int = 4,
) -> list[PlannedQuery]:
    """Plan bounded diagnostic queries. Pure function of terms, touchpoints, catalog."""
    logger.debug(
        "diagnostic plan requested terms=%d touchpoints=%d tables=%d",
        len(terms),
        len(touchpoints),
        len(catalog),
    )
    candidates = _candidate_tables(terms, touchpoints, catalog)
    index = _qualified_table_index(catalog)
    date_terms = [term for term in terms if term and _is_date_term(term)]
    anchor_term = date_terms[0] if date_terms else None
    plans: list[PlannedQuery] = []
    for schema in candidates:
        if len(plans) >= max_queries:
            break
        name = schema.table_ref.table_name
        columns = _columns_for(schema)
        emitted = False
        if anchor_term is not None:
            temporal = _temporal_plans(schema, anchor_term, row_limit)
            emitted = bool(temporal)
            for plan in temporal:
                if len(plans) >= max_queries:
                    break
                plans.append(plan)
            if len(plans) >= max_queries:
                break
        filters = _filters_for(schema, terms)
        if filters:
            plans.append(
                PlannedQuery(
                    kind=PlanReason.PK_LOOKUP,
                    table=name,
                    columns=columns,
                    filters=tuple(filters),
                    limit=min(row_limit, 100),
                )
            )
            continue
        joined: PlannedQuery | None = None
        for foreign in schema.foreign_keys:
            parent = _match_qualified_table(index, None, foreign.ref_table)
            if parent is None or not foreign.columns or not foreign.ref_columns:
                continue
            if len(plans) >= max_queries:
                break
            joined = PlannedQuery(
                kind=PlanReason.FK_JOIN,
                table=name,
                columns=columns,
                joins=(
                    PlannedJoin(
                        table=parent.table_ref.table_name,
                        left_column=foreign.columns[0],
                        right_column=foreign.ref_columns[0],
                    ),
                ),
                limit=min(row_limit, 100),
            )
            plans.append(joined)
            break
        if joined is None and not emitted and len(plans) < max_queries:
            order: tuple[str, ...] = schema.primary_key[:1]
            plans.append(
                PlannedQuery(
                    kind=PlanReason.RECENCY if order else PlanReason.EXISTENCE,
                    table=name,
                    columns=() if not order else columns,
                    order_by=order,
                    order_desc=bool(order),
                    limit=min(row_limit, 20),
                )
            )
    logger.debug("diagnostic plan produced plans=%d", len(plans))
    return plans


__all__ = [
    "DiagnosticQuestion",
    "PlannedFilter",
    "PlannedJoin",
    "PlannedQuery",
    "DiagnosticEvidence",
    "DiagnosticQuestion",
    "DiagnosticRow",
    "DiagnosticRunner",
    "PlannedQueryError",
    "PlanReason",
    "VerbatimQuery",
    "build_final",
    "build_statement",
    "build_template",
    "plan_queries",
    "template_hash",
    "validate_select_only",
]


class DiagnosticRow(BaseModel):
    """One diagnostic row. Tenant attribution happens at the evidence edge."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    ref: str = Field(min_length=1, description="Stable reference: table or table:pk.")
    snippet: str = Field(
        default="", description="Scalar columns rendered; full values by contract."
    )
    evaluated_at: datetime | None = Field(
        default=None, description="When this row was read; honesty marker, not data."
    )
    version: str | None = Field(
        default=None, description="Row version marker when the dialect exposes one."
    )


class DiagnosticEvidence(BaseModel):
    """Planned rows plus truncation. Empty rows are valid; errors raise."""

    model_config = ConfigDict(frozen=True)

    rows: tuple[DiagnosticRow, ...] = Field(default=())
    truncated: bool = Field(default=False, description="True when row or byte ceilings cut.")
    partial: bool = Field(
        default=False, description="True when no-flashback replay cannot prove currency."
    )
    note: str = Field(default="", description="Why partial; empty when observed.")


class DiagnosticRunner:
    """Plan, guard, bank, and execute diagnostic SQL. Failures raise, never degrade."""

    def __init__(
        self,
        grants: GrantPort,
        catalog: DatabaseCatalogPort,
        code_facts: CodeFactsPort,
        mcp_ports: dict[str, McpQueryPort],
        mcp_server_names: dict[str, str],
        bank: QueryBankPort,
        config: DiagnosticQueryConfig | None = None,
    ) -> None:
        self._grants = grants
        self._catalog = catalog
        self._code_facts = code_facts
        self._mcp_ports = mcp_ports
        self._mcp_server_names = mcp_server_names
        self._bank = bank
        self._config = config or DiagnosticQueryConfig()

    @property
    def timeout_budget_s(self) -> float:
        """Outer deadline covering the whole retry loop plus slack."""
        return self.timeout_budget_for(1)

    def timeout_budget_for(self, source_count: int) -> float:
        """Outer deadline scaled to the sequential per-source retry loops.

        Each source burns up to timeout_s per attempt; the +60s slack covers
        planning and reflection once, not per source.
        """
        per_source = self._config.timeout_s * self._config.max_attempts
        return per_source * max(source_count, 1) + 60.0

    async def _touchpoints_for_sources(
        self,
        corpus: CheckoutCorpus,
        scope: RevisionScope,
        sources: list[DatasourceRef],
    ) -> tuple[DbOperationRef, ...]:
        """Resolve static touchpoints per distinct source namespace, unioned.

        Touchpoints match by table name against each source catalog, so a
        single-namespace resolution silently drops tables that only exist
        under another source's namespace.
        """
        from inquest.code_intel.facts import CodeFactsRequest

        namespaces: list[str] = []
        for source in sources:
            if source.datasource_id not in namespaces:
                namespaces.append(source.datasource_id)
        resolved: list[DbOperationRef] = []
        for datasource_id in namespaces:
            facts = await run_blocking(
                self._code_facts.resolve,
                CodeFactsRequest(
                    scope=scope,
                    documents=list(corpus.facts_docs),
                    datasource_id=datasource_id,
                ),
            )
            resolved.extend(facts.db_operations)
        return tuple(dict.fromkeys(resolved))

    @traced("runtime.diagnostic.ask")
    @timed("runtime.diagnostic.ask")
    async def ask(
        self,
        question: DiagnosticQuestion,
        corpus: CheckoutCorpus,
        scope: RevisionScope,
        sources: list[DatasourceRef],
        row_limit: int | None = None,
        table_allowlist: tuple[str, ...] | None = None,
        verbatim_sql: str | None = None,
    ) -> DiagnosticEvidence:
        """Run one diagnostic question end to end. Raises on failure; empty is valid."""
        from inquest.runtime.db import DatabaseCatalogRequest
        from inquest.runtime.querybank import SavedQuery, template_dependencies

        config = self._config
        limit = min(row_limit or config.row_limit, config.row_limit)
        _check_as_of(question)
        asked_at = datetime.now(UTC)
        is_partial, partial_note = _partial_for(question, asked_at)
        logger.debug(
            "diagnostic ask requested tenant_id=%s datasource_ids=%s terms=%d verbatim=%s",
            question.tenant_id,
            ",".join(sorted(s.datasource_id for s in sources)),
            len(question.query_terms),
            verbatim_sql is not None,
        )
        if verbatim_sql is not None:
            return await self._ask_verbatim(question, verbatim_sql, sources, limit)
        touchpoints = question.touchpoints
        if not touchpoints:
            touchpoints = await self._touchpoints_for_sources(corpus, scope, sources)
        gathered: list[DiagnosticRow] = []
        truncated = False
        seen: set[tuple[str, str, str]] = set()
        for source in sources:
            captured = await asyncio.wait_for(
                self._catalog.capture(
                    DatabaseCatalogRequest(
                        tenant_id=question.tenant_id,
                        source=source,
                        table_allowlist=table_allowlist,
                    )
                ),
                timeout=config.timeout_s,
            )
            catalog = [t for t in captured.tables if t.table_ref.datasource_id]
            index = _table_index(catalog)
            qindex = _qualified_table_index(catalog)
            plans = plan_queries(
                question.query_terms,
                touchpoints,
                catalog,
                row_limit=limit,
                max_queries=config.max_queries_per_pull,
            )
            allowed = self._gate_tables(
                question,
                source,
                [p.table for p in plans] + [j.table for p in plans for j in p.joins],
                qindex,
            )
            plans = [
                p for p in plans if p.table in allowed and all(j.table in allowed for j in p.joins)
            ]
            if not plans:
                continue
            port, server = self._port_for(source.datasource_id)
            for plan in plans:
                template = build_template(plan, index)
                query_id = template_hash(template, plan.tables, source.dialect.value)
                from inquest.runtime.querybank import revalidate

                def _grant_check(table: TableRef, source_id: str = source.datasource_id) -> bool:
                    return any(
                        self._grants.check(
                            question.tenant_id,
                            "db.read",
                            source_id,
                            resource,
                        ).allow
                        for resource in grant_resource_forms(
                            table.schema_name or "", table.table_name
                        )
                    )

                from inquest.runtime.querybank import JoinDependency

                required_columns: dict[str, tuple[str, ...]] = {plan.table: plan.columns}
                for join in plan.joins:
                    required_columns[plan.table] = tuple(
                        dict.fromkeys((*required_columns[plan.table], join.left_column))
                    )
                    required_columns[join.table] = (join.right_column,)
                stored = self._bank.save(
                    SavedQuery(
                        id=query_id,
                        tenant_id=question.tenant_id,
                        template=template,
                        dependencies=template_dependencies(
                            plan.tables,
                            required_columns,
                            tuple(
                                JoinDependency(
                                    left_table=TableRef(
                                        datasource_id=source.datasource_id,
                                        table_name=plan.table,
                                    ),
                                    left_column=join.left_column,
                                    right_table=TableRef(
                                        datasource_id=source.datasource_id,
                                        table_name=join.table,
                                    ),
                                    right_column=join.right_column,
                                )
                                for join in plan.joins
                            ),
                            plan.kind,
                            source.dialect,
                            catalog,
                            source.datasource_id,
                        ),
                        dialect=source.dialect,
                        reason=plan.kind,
                        created=datetime.now(UTC),
                    )
                )

                if not revalidate(stored, catalog, _grant_check):
                    missing = [
                        dependency.table.table_name
                        for dependency in stored.dependencies.tables
                        if _match_qualified_table(
                            qindex,
                            dependency.table.schema_name,
                            dependency.table.table_name,
                        )
                        is None
                    ]
                    logger.warning(
                        "diagnostic template unresolvable tenant_id=%s query=%s missing=%s",
                        question.tenant_id,
                        query_id[:12],
                        bounded(missing),
                    )
                    raise PlannedQueryError(
                        f"stale diagnostic template: {query_id[:12]} missing={','.join(missing)}"
                    )
                final_sql = build_final(plan, index, source.dialect.value)
                validate_select_only(final_sql)
                result = await execute_with_retry(port, final_sql, config, server)
                _ = self._bank.record_execution(question.tenant_id, query_id, datetime.now(UTC))
                rows, cut = _render_rows(
                    result.rows,
                    plan,
                    source.datasource_id,
                    limit,
                    config.max_bytes,
                    asked_at,
                    _version_column(plan),
                )
                truncated = truncated or cut or result.truncated
                gathered.extend(_dedupe_rows(rows, seen))
                if len(gathered) >= limit:
                    truncated = True
                    break
            if len(gathered) >= limit:
                truncated = True
                break
        logger.info(
            "diagnostic ask completed tenant_id=%s rows=%d truncated=%s",
            question.tenant_id,
            min(len(gathered), limit),
            truncated,
        )
        return DiagnosticEvidence(
            rows=tuple(gathered[:limit]), truncated=truncated, partial=is_partial, note=partial_note
        )

    def _gate_tables(
        self,
        question: DiagnosticQuestion,
        source: DatasourceRef,
        tables: list[str],
        index: dict[tuple[str, str], TableSchema],
    ) -> set[str]:
        """Grant-gate every planned table. First refusal fails the pull closed.

        Existence resolves qualified-or-unambiguous-bare: an ambiguous bare
        name matches no schema and the plan drops it rather than running
        against the wrong one.
        """
        allowed: set[str] = set()
        for name in dict.fromkeys(tables):
            matched = _match_qualified_table(index, None, name)
            if matched is None:
                logger.debug(
                    "diagnostic table unresolvable tenant_id=%s datasource_id=%s table=%s",
                    question.tenant_id,
                    source.datasource_id,
                    name,
                )
                continue
            schema = matched.table_ref.schema_name or ""
            refusal = None
            for resource in grant_resource_forms(schema, name):
                verdict = self._grants.check(
                    question.tenant_id, "db.read", source.datasource_id, resource
                )
                if verdict.allow:
                    refusal = None
                    break
                refusal = verdict
            if refusal is not None:
                logger.warning(
                    "diagnostic refused tenant_id=%s datasource_id=%s table=%s reason=%s",
                    question.tenant_id,
                    source.datasource_id,
                    name,
                    refusal.reason.value,
                )
                from inquest.runtime.db import DatasourceRefusedError

                raise DatasourceRefusedError(name, refusal.reason.value)
            allowed.add(name)
        return allowed

    def _port_for(self, datasource_id: str) -> tuple[McpQueryPort, str]:
        """Bound adapter plus server name. Unconfigured has no miss vocabulary here."""
        from inquest.runtime.mcp import McpUnconfiguredError

        port = self._mcp_ports.get(datasource_id)
        if port is None:
            raise McpUnconfiguredError(f"no MCP server for datasource {datasource_id}")
        return port, self._mcp_server_names.get(datasource_id, datasource_id)

    async def _ask_verbatim(
        self,
        question: DiagnosticQuestion,
        verbatim_sql: str,
        sources: list[DatasourceRef],
        limit: int,
    ) -> DiagnosticEvidence:
        """Execute exact SQL text. Guardrailed, never rewritten; DB verdicts are data."""
        from inquest.foundation.mcp import McpExecutionError

        validate_select_only(verbatim_sql)
        _check_as_of(question)
        asked_at = datetime.now(UTC)
        is_partial, partial_note = _partial_for(question, asked_at)
        tables = _tables_in_sql(verbatim_sql)
        if not tables:
            raise PlannedQueryError("verbatim SQL references no tables")
        gathered: list[DiagnosticRow] = []
        truncated = False
        for source in sources:
            for name in tables:
                verdict = self._grants.check(
                    question.tenant_id, "db.read", source.datasource_id, name
                )
                if not verdict.allow:
                    logger.warning(
                        "diagnostic verbatim refused tenant_id=%s table=%s reason=%s",
                        question.tenant_id,
                        name,
                        verdict.reason.value,
                    )
                    from inquest.runtime.db import DatasourceRefusedError

                    raise DatasourceRefusedError(name, verdict.reason.value)
            port, server = self._port_for(source.datasource_id)
            try:
                result = await execute_with_retry(port, verbatim_sql, self._config, server)
            except McpExecutionError as exc:
                gathered.append(
                    DiagnosticRow(
                        datasource_id=source.datasource_id,
                        ref=tables[0],
                        snippet=str(exc),
                        evaluated_at=asked_at,
                    )
                )
                continue
            rows, cut = _render_verbatim(
                result.rows,
                source.datasource_id,
                tables[0],
                limit,
                self._config.max_bytes,
                asked_at,
            )
            truncated = truncated or cut or result.truncated
            gathered.extend(rows)
        return DiagnosticEvidence(
            rows=tuple(gathered[:limit]), truncated=truncated, partial=is_partial, note=partial_note
        )


def _check_as_of(question: DiagnosticQuestion) -> None:
    """Fail fast on unusable incident timestamps; flashback stays dormant."""
    if question.as_of is None:
        return
    if question.as_of.tzinfo is None or question.as_of.utcoffset() is None:
        raise PlannedQueryError("as_of must carry timezone info")
    if question.as_of > datetime.now(UTC):
        raise PlannedQueryError("as_of must not be in the future")


def _partial_for(question: DiagnosticQuestion, asked_at: datetime) -> tuple[bool, str]:
    """No flashback means an incident timestamp degrades to partial, never proof."""
    if question.as_of is None:
        return False, ""
    return True, (
        "no-flashback replay: rows evaluated at "
        f"{asked_at.isoformat()}, incident time {question.as_of.isoformat()}; "
        "re-run with flashback when available"
    )


def _tables_in_sql(sql: str) -> tuple[str, ...]:
    """Identifiers after FROM/JOIN in cleaned SQL. Grant scope, never a catalog claim."""
    cleaned = _strip_sql_noise(sql)
    ordered: list[str] = []
    for name in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w$]*)", cleaned, flags=re.IGNORECASE):
        if name not in ordered:
            ordered.append(name)
    return tuple(ordered)


def _version_column(plan: PlannedQuery) -> str | None:
    """Anchor column whose row value versions the observation.

    Single-anchor top-1 plans (max-effective, max-level) version on the anchor;
    windows span two bounds with no single version, so they carry only the
    read timestamp.
    """
    if plan.kind in (PlanReason.MAX_EFFECTIVE, PlanReason.MAX_LEVEL) and plan.filters:
        return plan.filters[0].column
    return None


def _render_rows(
    rows: Sequence[dict[str, str | int | float | bool | None]],
    plan: PlannedQuery,
    datasource_id: str,
    limit: int,
    max_bytes: int,
    evaluated_at: datetime,
    version_column: str | None = None,
) -> tuple[list[DiagnosticRow], bool]:
    """Map MCP rows onto diagnostic rows. Full values by contract."""
    import json as _json

    rendered: list[DiagnosticRow] = []
    for entry in rows[:limit]:
        pk = ""
        for key in (*plan.order_by, *entry.keys()):
            value = entry.get(key)
            if value is not None:
                pk = str(value)
                break
        ref = f"{plan.table}:{pk}" if pk else plan.table
        snippet = ", ".join(f"{key}={value}" for key, value in entry.items())
        snippet = f"{snippet}, evaluated_at={evaluated_at.isoformat()}"
        version: str | None = None
        if version_column is not None:
            marker = entry.get(version_column)
            if marker is not None:
                version = str(marker)
                snippet = f"{snippet}, version={version}"
        rendered.append(
            DiagnosticRow(
                datasource_id=datasource_id,
                ref=ref,
                snippet=snippet,
                evaluated_at=evaluated_at,
                version=version,
            )
        )
    payload = _json.dumps([row.model_dump(mode="json") for row in rendered]).encode("utf-8")
    truncated = len(rows) > limit
    while len(payload) > max_bytes and rendered:
        rendered.pop()
        payload = _json.dumps([row.model_dump(mode="json") for row in rendered]).encode("utf-8")
        truncated = True
    return rendered, truncated


def _render_verbatim(
    rows: Sequence[dict[str, str | int | float | bool | None]],
    datasource_id: str,
    table: str,
    limit: int,
    max_bytes: int,
    evaluated_at: datetime,
) -> tuple[list[DiagnosticRow], bool]:
    """Map verbatim rows keyed by the referenced table."""
    import json as _json

    rendered = [
        DiagnosticRow(
            datasource_id=datasource_id,
            ref=table,
            snippet=f"{', '.join(f'{key}={value}' for key, value in entry.items())}, "
            f"evaluated_at={evaluated_at.isoformat()}",
            evaluated_at=evaluated_at,
        )
        for entry in rows[:limit]
    ]
    payload = _json.dumps([row.model_dump(mode="json") for row in rendered]).encode("utf-8")
    truncated = len(rows) > limit
    while len(payload) > max_bytes and rendered:
        rendered.pop()
        payload = _json.dumps([row.model_dump(mode="json") for row in rendered]).encode("utf-8")
        truncated = True
    return rendered, truncated
