"""Analyzer catalog index. Pure join of reflected tables, code refs, and signals.

Builds one DatasourceCatalog per datasource from reflected TableSchema rows:
groups tables under SchemaNodes, counts code references per table with
case-insensitive (schema, name) matching, and flags owned and hot tables for
downstream ranking. Bare code references resolve only when unambiguous —
exactly one schema holds the name — otherwise they land in ambiguous and
never guess. No I/O, no grants, no snapshots; grant precedence lives with
the capture path in runtime.

Contract: static parse/link/rank in tables.py share this qualified matching —
qualified refs pin (schema, name), bare refs resolve only when unambiguous.
The runtime diagnostic planner still matches by bare name and resolves
qualified in a later phase; never feed its bare resolutions into this index.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.model import DbOperationRef, OutcomeStatus, TableRef, TableSchema
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class AnalyzedTable(BaseModel):
    """One indexed table with its code and liveness signals attached."""

    model_config = ConfigDict(frozen=True)

    table: TableRef = Field(description="Ranked table identity.")
    outcome: OutcomeStatus = Field(
        default=OutcomeStatus.UNRESOLVED, description="RESOLVED once code references it."
    )
    code_hits: int = Field(default=0, ge=0, description="Matched code operations.")
    owned: bool = Field(default=False, description="Named in the repo owns list.")
    row_count: int | None = Field(default=None, ge=0, description="Live rows, when known.")
    hot: bool = Field(default=False, description="Referenced and non-empty.")


class SchemaNode(BaseModel):
    """Tables sharing one schema. Empty name holds schema-less tables."""

    model_config = ConfigDict(frozen=True)

    schema_name: str = Field(default="", description="Schema or owner; empty when unreported.")
    tables: tuple[AnalyzedTable, ...] = Field(default=(), description="Name-sorted members.")


class DatasourceCatalog(BaseModel):
    """Indexed catalog for one datasource. Missing names are as-written."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    schemas: tuple[SchemaNode, ...] = Field(default=(), description="Name-sorted nodes.")
    missing: tuple[str, ...] = Field(
        default=(), description="Code refs matching no catalog table, sorted."
    )
    ambiguous: tuple[str, ...] = Field(
        default=(), description="Bare refs matching several schemas, sorted."
    )


_QUOTE_CHARS = "\"'`"


def _strip_identifier(part: str) -> str:
    """Unquote one identifier and trim whitespace. Mirrors the table-link convention."""
    text = part.strip()
    if len(text) >= 2 and text[0] in _QUOTE_CHARS and text[-1] == text[0]:
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        return text[1:-1]
    return text


def split_table_name(name: str) -> tuple[str | None, str]:
    """Split an as-written ref into (schema or None, table).

    The table is the last segment and the schema the penultimate one;
    earlier segments are dropped. Quoting is ignored throughout.
    """
    parts = [_strip_identifier(part) for part in name.split(".")]
    if len(parts) > 1:
        return parts[-2] or None, parts[-1]
    return None, parts[-1]


def split_table_ref(table_ref: TableRef) -> tuple[str | None, str]:
    """Split a table ref into (schema or None, bare name).

    An explicit schema_name wins; otherwise a dotted table_name supplies the
    schema. Shared by the index and the static table linker so both split
    refs one way.
    """
    schema = table_ref.schema_name or None
    if schema is None and "." in table_ref.table_name:
        schema, _ = split_table_name(table_ref.table_name)
    _, bare = split_table_name(table_ref.table_name)
    return schema, bare


def match_table(tables: list[TableSchema], schema: str | None, name: str) -> TableSchema | None:
    """Match one ref against the catalog, case-insensitively.

    A qualified ref pins (schema, name); a miss falls back to a bare
    resolution, because static catalogs often omit schemas the code names.
    A bare ref resolves only when unambiguous — exactly one table bears the
    name — otherwise None so the caller records ambiguity instead of
    guessing. Quoting is ignored throughout.
    """
    wanted_schema = (schema or "").casefold()
    wanted_name = name.casefold()
    if wanted_schema:
        for candidate in tables:
            if (
                candidate.schema_name.casefold() == wanted_schema
                and candidate.table_ref.table_name.casefold() == wanted_name
            ):
                return candidate
    hits = [
        candidate
        for candidate in tables
        if candidate.table_ref.table_name.casefold() == wanted_name
    ]
    return hits[0] if len(hits) == 1 else None


def grant_resource_forms(schema: str, table: str) -> tuple[str, ...]:
    """Grant resource names, qualified first with bare fallback.

    Capture checks each form in order and records which one permitted, so
    schema-scoped grants win while legacy bare grants keep working.
    """
    if schema:
        return (f"{schema}.{table}", table)
    return (table,)


@traced("code.catalog.build_index")
@timed("code.catalog.build_index")
def build_catalog_index(
    tables: tuple[TableSchema, ...] | list[TableSchema],
    operations: tuple[DbOperationRef, ...] = (),
    owns: tuple[str, ...] = (),
    row_counts: dict[str, int] | None = None,
    datasource_id: str = "",
    hot_min_rows: int = 1,
) -> DatasourceCatalog:
    """Index reflected tables with code hits, owns, and hot flags attached.

    owns and row_counts keys are bare or qualified table names,
    case-insensitive, matching the ranking convention. Qualified
    "schema.name" row-count keys win over bare keys.
    """
    logger.debug(
        "catalog index requested tables=%d operations=%d owns=%d",
        len(tables),
        len(operations),
        len(owns),
    )
    catalog = list(tables)
    order = {id(entry): index for index, entry in enumerate(catalog)}
    owned = {name.casefold() for name in owns}
    counts = row_counts or {}
    hits: dict[int, int] = {}
    missing: set[str] = set()
    ambiguous: set[str] = set()
    for operation in operations:
        ref = operation.table_ref
        schema, bare = split_table_ref(ref)
        matched = match_table(catalog, schema, bare)
        if matched is not None:
            index = order[id(matched)]
            hits[index] = hits.get(index, 0) + 1
            continue
        if (
            schema is None
            and sum(1 for t in catalog if t.table_ref.table_name.casefold() == bare.casefold()) > 1
        ):
            ambiguous.add(ref.table_name)
        else:
            missing.add(ref.table_name)
    resolved_id = datasource_id or next((t.table_ref.datasource_id for t in catalog), "default")
    members: dict[str, list[AnalyzedTable]] = {}
    for index, schema_table in enumerate(catalog):
        key = schema_table.schema_name
        bare_key = schema_table.table_ref.table_name.casefold()
        qualified_key = f"{key}.{schema_table.table_ref.table_name}".casefold()
        row_count = counts.get(qualified_key, counts.get(bare_key))
        code_hits = hits.get(index, 0)
        is_owned = bare_key in owned or qualified_key in owned
        hot = code_hits > 0 and (row_count or 0) >= hot_min_rows
        members.setdefault(key, []).append(
            AnalyzedTable(
                table=schema_table.table_ref,
                outcome=OutcomeStatus.RESOLVED if code_hits else OutcomeStatus.UNRESOLVED,
                code_hits=code_hits,
                owned=is_owned,
                row_count=row_count,
                hot=hot,
            )
        )
    nodes = tuple(
        SchemaNode(
            schema_name=key,
            tables=tuple(sorted(members[key], key=lambda m: m.table.table_name.casefold())),
        )
        for key in sorted(members, key=str.casefold)
    )
    result = DatasourceCatalog(
        datasource_id=resolved_id,
        schemas=nodes,
        missing=tuple(sorted(missing, key=str.casefold)),
        ambiguous=tuple(sorted(ambiguous, key=str.casefold)),
    )
    logger.info(
        "catalog indexed datasource_id=%s schemas=%d tables=%d missing=%s ambiguous=%s",
        result.datasource_id,
        len(result.schemas),
        sum(len(node.tables) for node in result.schemas),
        bounded(result.missing),
        bounded(result.ambiguous),
    )
    return result


__all__ = [
    "AnalyzedTable",
    "DatasourceCatalog",
    "SchemaNode",
    "build_catalog_index",
    "grant_resource_forms",
    "match_table",
    "split_table_name",
    "split_table_ref",
]
