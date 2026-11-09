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
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects import sqlite

from inquest.code_intel.catalog import grant_resource_forms
from inquest.code_intel.facts import CodeFactsPort
from inquest.code_intel.model import DbOperationRef, RevisionScope, TableSchema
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


class PlannedFilter(BaseModel):
    """One equality predicate. Values are scalars only, never interpolated."""

    model_config = ConfigDict(frozen=True)

    column: str = Field(min_length=1, description="Allowlisted column name.")
    op: Literal["eq"] = Field(default="eq", description="Only equality in v1.")
    value: str | int | float | bool | None = Field(description="Bound value.")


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
        """Bound values in filter order. Never logged, never stored."""
        return tuple(f.value for f in self.filters)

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
    for filtr in query.filters:
        statement = statement.where(base.c[filtr.column] == filtr.value)
    for column in query.order_by:
        if column in base.c:
            expression = base.c[column]
            statement = statement.order_by(expression.desc() if query.order_desc else expression)
    return statement.limit(query.limit)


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
            term in schema.table_ref.table_name.lower() for term in lowered_terms
        ):
            continue
        seen.add(key)
        ordered.append(schema)
    lowered = lowered_terms
    for schema in catalog:
        name = schema.table_ref.table_name
        key = (schema.table_ref.schema_name or "", name)
        if key in seen:
            continue
        haystack = f"{name} {' '.join(column.name for column in schema.columns)}".lower()
        if any(term and term in haystack for term in lowered):
            seen.add(key)
            ordered.append(schema)
    return ordered


def _filters_for(schema: TableSchema, terms: tuple[str, ...]) -> list[PlannedFilter]:
    """Bind numeric terms to name-matched columns, else to a single-column PK."""
    numeric = [term for term in terms if _is_numeric_term(term)]
    if not numeric:
        return []
    lowered = [term.lower() for term in terms if not _is_numeric_term(term)]
    columns = [column.name for column in schema.columns]
    for column in columns:
        if any(term and term in column.lower() for term in lowered):
            try:
                return [PlannedFilter(column=column, value=int(numeric[0]))]
            except ValueError:
                return [PlannedFilter(column=column, value=numeric[0])]
    if len(schema.primary_key) == 1:
        try:
            return [PlannedFilter(column=schema.primary_key[0], value=int(numeric[0]))]
        except ValueError:
            return [PlannedFilter(column=schema.primary_key[0], value=numeric[0])]
    return []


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
    plans: list[PlannedQuery] = []
    for schema in candidates:
        if len(plans) >= max_queries:
            break
        name = schema.table_ref.table_name
        columns = _columns_for(schema)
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
        if joined is None and len(plans) < max_queries:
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


class DiagnosticEvidence(BaseModel):
    """Planned rows plus truncation. Empty rows are valid; errors raise."""

    model_config = ConfigDict(frozen=True)

    rows: tuple[DiagnosticRow, ...] = Field(default=())
    truncated: bool = Field(default=False, description="True when row or byte ceilings cut.")


def catalog_fingerprint(catalog: Sequence[TableSchema]) -> str:
    """Content hash of a live catalog. Reuse trigger for banked templates."""
    from inquest.runtime.db import ReflectedColumn, ReflectedTable, fingerprint_tables

    reflected = [
        ReflectedTable(
            name=schema.table_ref.table_name,
            schema_name=schema.table_ref.schema_name,
            columns=tuple(
                ReflectedColumn(name=c.name, data_type=c.data_type, nullable=c.nullable)
                for c in schema.columns
            ),
            primary_key=tuple(schema.primary_key),
            foreign_keys=tuple(schema.foreign_keys),
        )
        for schema in catalog
    ]
    return fingerprint_tables(reflected)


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
        from inquest.runtime.querybank import SavedQuery, template_tables

        config = self._config
        limit = min(row_limit or config.row_limit, config.row_limit)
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
                        max_tables=500,
                    )
                ),
                timeout=config.timeout_s,
            )
            catalog = [t for t in captured.tables if t.table_ref.datasource_id]
            fingerprint = catalog_fingerprint(catalog)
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
                stored = self._bank.save(
                    SavedQuery(
                        id=query_id,
                        tenant_id=question.tenant_id,
                        template=template,
                        tables=template_tables(plan.tables, source.datasource_id),
                        dialect=source.dialect,
                        reason=plan.kind,
                        created=datetime.now(UTC),
                        catalog_hash=fingerprint,
                    )
                )
                stored_tables = [table.table_name for table in stored.tables]
                from functools import partial

                from inquest.runtime.querybank import revalidate

                resolve = partial(_match_qualified_table, qindex, None)
                if not revalidate(stored, fingerprint, resolve):
                    missing = sorted(name for name in stored_tables if resolve(name) is None)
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
                _ = self._bank.record_execution(
                    question.tenant_id, query_id, datetime.now(UTC), fingerprint
                )
                rows, cut = _render_rows(
                    result.rows, plan, source.datasource_id, limit, config.max_bytes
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
        return DiagnosticEvidence(rows=tuple(gathered[:limit]), truncated=truncated)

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
                    )
                )
                continue
            rows, cut = _render_verbatim(
                result.rows, source.datasource_id, tables[0], limit, self._config.max_bytes
            )
            truncated = truncated or cut or result.truncated
            gathered.extend(rows)
        return DiagnosticEvidence(rows=tuple(gathered[:limit]), truncated=truncated)


def _tables_in_sql(sql: str) -> tuple[str, ...]:
    """Identifiers after FROM/JOIN in cleaned SQL. Grant scope, never a catalog claim."""
    cleaned = _strip_sql_noise(sql)
    ordered: list[str] = []
    for name in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w$]*)", cleaned, flags=re.IGNORECASE):
        if name not in ordered:
            ordered.append(name)
    return tuple(ordered)


def _render_rows(
    rows: Sequence[dict[str, str | int | float | bool | None]],
    plan: PlannedQuery,
    datasource_id: str,
    limit: int,
    max_bytes: int,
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
        rendered.append(DiagnosticRow(datasource_id=datasource_id, ref=ref, snippet=snippet))
    payload = _json.dumps([row.model_dump() for row in rendered]).encode("utf-8")
    truncated = len(rows) > limit
    while len(payload) > max_bytes and rendered:
        rendered.pop()
        payload = _json.dumps([row.model_dump() for row in rendered]).encode("utf-8")
        truncated = True
    return rendered, truncated


def _render_verbatim(
    rows: Sequence[dict[str, str | int | float | bool | None]],
    datasource_id: str,
    table: str,
    limit: int,
    max_bytes: int,
) -> tuple[list[DiagnosticRow], bool]:
    """Map verbatim rows onto diagnostic rows keyed by the referenced table."""
    import json as _json

    rendered = [
        DiagnosticRow(
            datasource_id=datasource_id,
            ref=table,
            snippet=", ".join(f"{key}={value}" for key, value in entry.items()),
        )
        for entry in rows[:limit]
    ]
    payload = _json.dumps([row.model_dump() for row in rendered]).encode("utf-8")
    truncated = len(rows) > limit
    while len(payload) > max_bytes and rendered:
        rendered.pop()
        payload = _json.dumps([row.model_dump() for row in rendered]).encode("utf-8")
        truncated = True
    return rendered, truncated
