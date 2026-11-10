"""JPA entity to table-schema binding. Declarations in, hubs out.

Synthesizes TableSchema hubs from mapping findings so DDL-less estates
(Spring Data JPA, Hibernate XML mappings) rank key tables on the same
footing as SQL-backed ones. DDL parsing stays the catalog of record;
this module only adds hubs DDL never saw, and link_tables merges them
with DDL winning every conflict.

Naming follows the two-phase Hibernate contract: implicit (logical) names
resolve when the annotation is absent, physical naming always applies
unless the identifier is quoted. Detection order is explicit config, then
the Spring Boot chain when the checkout smells like Spring, then the
Hibernate defaults. Whatever chain ran is recorded in the result;
custom strategy classes stay explicit unknown, never a guess.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.db_mapping import DbMappingFinding, DbMappingKind
from inquest.code_intel.model import ColumnSchema, ForeignKeyRef, TableRef, TableSchema
from inquest.code_intel.resources import CodeConfigDocument
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_SPRING_HUMP_RE = re.compile(r"(?<=[a-z0-9])([A-Z])")
_SPRING_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_NAMING_CONFIG_KEYS = (
    "spring.jpa.hibernate.naming.physical-strategy",
    "spring.jpa.hibernate.naming.implicit-strategy",
    "hibernate.physical_naming_strategy",
    "hibernate.implicit_naming_strategy",
)


class NamingChain(BaseModel):
    """Resolved two-phase naming. Recorded in the result, never silent."""

    model_config = ConfigDict(frozen=True)

    implicit: str = Field(
        default="jpa", description="Implicit strategy: jpa, legacy-hbm, or spring."
    )
    physical: str = Field(default="identity", description="Physical strategy: identity or spring.")
    evidence: str = Field(default="", description="Why this chain: config key, framework, default.")


class EntityBindingRequest(BaseModel):
    """Bind entity mappings to table schemas for one datasource."""

    model_config = ConfigDict(frozen=True)

    findings: list[DbMappingFinding] = Field(default_factory=list)
    configs: list[CodeConfigDocument] = Field(default_factory=list)
    datasource_id: str = Field(min_length=1, description="Datasource owning the bound hubs.")


class EntityBindingResult(BaseModel):
    """Synthesized hubs plus explicit gaps. DDL merge happens downstream."""

    model_config = ConfigDict(frozen=True)

    tables: list[TableSchema] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    naming: NamingChain = Field(default_factory=NamingChain)


def _physical_identity(name: str) -> str:
    """Hibernate default: the logical name is the physical name."""
    return name


def _physical_spring(name: str) -> str:
    """Spring Boot chain: dots to underscores, humps to underscores, lowercase."""
    text = name.replace(".", "_")
    text = _SPRING_ACRONYM_RE.sub(r"\1_\2", text)
    text = _SPRING_HUMP_RE.sub(r"_\1", text)
    return text.lower()


def detect_naming(
    configs: list[CodeConfigDocument], spring_hint: bool = False
) -> tuple[NamingChain, list[str]]:
    """Resolve the naming chain from config, else framework, else defaults.

    An explicit strategy setting always wins. A custom (non-built-in) class
    resolves to the default chain plus an explicit unknown naming the class:
    behavior stays mirrored, never invented.
    """
    unknowns: list[str] = []
    implicit = "jpa"
    physical = "identity"
    evidence = "hibernate defaults"
    for config in configs:
        lowered = config.text.lower()
        if "spring." in lowered or "spring:" in lowered:
            implicit, physical = "spring", "spring"
            evidence = f"spring config {config.path}"
            break
    else:
        if spring_hint:
            implicit, physical = "spring", "spring"
            evidence = "spring framework markers"
    for config in configs:
        for raw in config.text.splitlines():
            stripped = raw.strip()
            if stripped.startswith("#") or ("=" not in stripped and ":" not in stripped):
                continue
            key, value = re.split(r"\s*[:=]\s*", stripped, maxsplit=1)
            key = key.strip()
            if key not in _NAMING_CONFIG_KEYS:
                continue
            value = value.strip().strip("\"'").rstrip(";")
            short = value.rsplit(".", 1)[-1]
            if "mplicit" in key:
                if short in ("JpaCompliantImpl", "jpa", "default", "SpringImplicitNamingStrategy"):
                    implicit = "spring" if "Spring" in short else "jpa"
                    evidence = f"config {key}={value}"
                elif short in ("LegacyHbmImpl", "legacy-hbm"):
                    implicit = "legacy-hbm"
                    evidence = f"config {key}={value}"
                else:
                    unknowns.append(f"custom-naming:{value}")
                    evidence = f"config {key}={value} (custom, defaults apply)"
            elif short in ("StandardImpl", "identity"):
                physical = "identity"
                evidence = f"config {key}={value}"
            elif "Spring" in short:
                physical = "spring"
                evidence = f"config {key}={value}"
            else:
                unknowns.append(f"custom-naming:{value}")
                evidence = f"config {key}={value} (custom, defaults apply)"
    return NamingChain(implicit=implicit, physical=physical, evidence=evidence), unknowns


def _is_spring(findings: list[DbMappingFinding]) -> bool:
    """Spring markers: repository findings only ever come from Spring Data."""
    return any(item.kind is DbMappingKind.REPOSITORY_TABLE for item in findings)


def _physical(name: str, quoted: bool, chain: NamingChain) -> str:
    """Physical phase. Quoted identifiers bypass, everything else converts."""
    if not name or quoted:
        return name
    if chain.physical == "spring":
        return _physical_spring(name)
    return _physical_identity(name)


def bind_entity_tables(request: EntityBindingRequest) -> EntityBindingResult:
    """Synthesize TableSchema hubs from mapping findings. Pure function."""
    chain, unknowns = detect_naming(
        list(request.configs), spring_hint=_is_spring(list(request.findings))
    )
    return _bind(request, chain, list(unknowns))


@traced("code_intel.entity_binding.bind")
@timed("code_intel.entity_binding.bind")
def _bind(
    request: EntityBindingRequest, chain: NamingChain, unknowns: list[str]
) -> EntityBindingResult:
    """Catalog-gate findings, then fold entity groups, join groups, secondaries."""
    logger.debug(
        "entity binding requested datasource_id=%s findings=%d configs=%d",
        request.datasource_id,
        len(request.findings),
        len(request.configs),
    )
    gated = [
        item
        for item in request.findings
        if not (item.catalog and item.catalog != request.datasource_id)
    ]
    entity_tables = {
        item.symbol: item.table for item in gated if item.kind is DbMappingKind.ENTITY_TABLE
    }
    pk_columns = _primary_keys(gated, chain)
    embeddables = _embeddable_columns(gated, chain)
    tables: list[TableSchema] = []
    seen: set[tuple[str, str]] = set()
    declared_resolved = {
        item.table or item.symbol: (
            item.table
            if item.strategy == "quoted"
            else _physical(item.table or item.symbol, False, chain)
        )
        for item in gated
        if item.kind is DbMappingKind.ENTITY_TABLE
    }
    by_class = {
        item.symbol: declared_resolved.get(item.table or item.symbol, item.symbol)
        for item in gated
        if item.kind is DbMappingKind.ENTITY_TABLE
    }

    def emit(schema: TableSchema) -> None:
        key = (schema.schema_name, schema.table_ref.table_name)
        if key not in seen:
            seen.add(key)
            tables.append(schema)

    for item in gated:
        if item.kind is not DbMappingKind.ENTITY_TABLE:
            continue
        if any(
            other.kind is DbMappingKind.INHERITANCE
            and other.strategy == "mapped-superclass"
            and other.symbol == item.symbol
            for other in gated
        ):
            continue
        quoted = item.strategy == "quoted"
        table_name = item.table if quoted else _physical(item.table or item.symbol, quoted, chain)
        emit(
            _entity_hub(
                item,
                table_name,
                gated,
                entity_tables,
                declared_resolved,
                by_class,
                pk_columns,
                embeddables,
                chain,
                request.datasource_id,
                unknowns,
            )
        )
    for hub in _join_table_hubs(
        gated,
        entity_tables,
        declared_resolved,
        by_class,
        chain,
        request.datasource_id,
        unknowns,
    ):
        emit(hub)
    for hub in _secondary_hubs(gated, entity_tables, pk_columns, chain, request.datasource_id):
        emit(hub)
    tables.sort(key=lambda schema: (schema.schema_name, schema.table_ref.table_name))
    logger.info(
        "entity binding bound datasource_id=%s tables=%d unknowns=%s naming=%s",
        request.datasource_id,
        len(tables),
        bounded(sorted(set(unknowns))),
        chain.evidence,
    )
    return EntityBindingResult(tables=tables, unknowns=sorted(set(unknowns)), naming=chain)


def _primary_keys(gated: list[DbMappingFinding], chain: NamingChain) -> dict[str, list[str]]:
    """Entity class to resolved PK columns. Implicit names run the chain."""
    out: dict[str, list[str]] = {}
    for item in gated:
        if item.kind is not DbMappingKind.ENTITY_ID or item.strategy == "id-class":
            continue
        owner = item.symbol.rsplit(".", 1)[0] if "." in item.symbol else item.symbol
        attr = item.symbol.rsplit(".", 1)[-1]
        resolved = item.column or _physical(attr, False, chain)
        out.setdefault(owner, [])
        if resolved and resolved not in out[owner]:
            out[owner].append(resolved)
    return out


def _embeddable_columns(
    gated: list[DbMappingFinding], chain: NamingChain
) -> dict[str, list[tuple[str, str, str]]]:
    """Embeddable class to (attribute, column, declared type) rows."""
    out: dict[str, list[tuple[str, str, str]]] = {}
    for item in gated:
        if item.kind is not DbMappingKind.ENTITY_COLUMN:
            continue
        owner = item.symbol.rsplit(".", 1)[0] if "." in item.symbol else ""
        attr = item.symbol.rsplit(".", 1)[-1]
        if not owner or item.table:
            continue
        out.setdefault(owner, []).append((attr, item.column, item.declared_type))
    resolved: dict[str, list[tuple[str, str, str]]] = {}
    for owner, rows in out.items():
        is_embeddable = any(
            item.kind is DbMappingKind.EMBEDDABLE and item.symbol == owner for item in gated
        )
        if is_embeddable:
            resolved[owner] = rows
    _ = chain
    return resolved


def _entity_hub(
    head: DbMappingFinding,
    table_name: str,
    gated: list[DbMappingFinding],
    entity_tables: dict[str, str],
    declared_resolved: dict[str, str],
    by_class: dict[str, str],
    pk_columns: dict[str, list[str]],
    embeddables: dict[str, list[tuple[str, str, str]]],
    chain: NamingChain,
    datasource_id: str,
    unknowns: list[str],
) -> TableSchema:
    """One entity plus its columns, PKs, embedded inlines, and FK edges."""
    owner = head.symbol
    columns: dict[str, ColumnSchema] = {}
    primary: list[str] = []
    foreign: list[ForeignKeyRef] = []

    def add_column(name: str, declared: str, attr: str, *, pk: bool = False) -> str:
        resolved = name or _physical(attr, False, chain)
        if resolved and resolved not in columns:
            columns[resolved] = ColumnSchema(name=resolved, data_type=declared or "unknown")
        if pk and resolved and resolved not in primary:
            primary.append(resolved)
        return resolved

    for item in gated:
        if item.symbol.rsplit(".", 1)[0] != owner and item.symbol != owner:
            continue
        attr = item.symbol.rsplit(".", 1)[-1]
        if item.kind is DbMappingKind.ENTITY_COLUMN and item.strategy in ("", "quoted"):
            add_column(item.column, item.declared_type, attr)
        elif item.kind is DbMappingKind.ENTITY_ID:
            if item.strategy == "id-class":
                continue
            add_column(item.column, item.declared_type, attr, pk=True)
        elif item.kind is DbMappingKind.ENTITY_COLUMN and item.strategy == "embedded":
            _inline_embedded(item, embeddables, columns, chain, gated, owner)
        elif item.kind is DbMappingKind.ENTITY_COLUMN and item.strategy == "override":
            add_column(item.column, item.declared_type, attr)
        elif item.kind is DbMappingKind.JOIN_COLUMN and item.symbol.rsplit(".", 1)[0] == owner:
            local = item.column or _default_fk_column(attr, item, entity_tables, pk_columns)
            add_column(local, "", attr)
            ref = _resolve_reference(item, declared_resolved, by_class, chain)
            if ref is None:
                unknowns.append(item.symbol)
            else:
                foreign.append(
                    ForeignKeyRef(
                        columns=(local,),
                        ref_table=ref,
                        ref_columns=(item.referenced_column,) if item.referenced_column else (),
                    )
                )
    schema_name = head.schema_name or None
    if schema_name and head.strategy != "quoted":
        schema_name = _physical(schema_name, False, chain)
    return TableSchema(
        table_ref=TableRef(
            datasource_id=datasource_id, schema_name=schema_name, table_name=table_name
        ),
        columns=tuple(columns[name] for name in sorted(columns)),
        primary_key=tuple(primary),
        foreign_keys=tuple(foreign),
    )


def _default_fk_column(
    attr: str,
    item: DbMappingFinding,
    entity_tables: dict[str, str],
    pk_columns: dict[str, list[str]],
) -> str:
    """JPA default FK column: attribute plus referenced PK, else the attribute."""
    by_table = {table: owner for owner, table in entity_tables.items()}
    owner = by_table.get(item.referenced_table, "")
    pks = pk_columns.get(owner, [])
    if pks:
        return f"{attr}_{pks[0]}"
    return attr


def _inline_embedded(
    item: DbMappingFinding,
    embeddables: dict[str, list[tuple[str, str, str]]],
    columns: dict[str, ColumnSchema],
    chain: NamingChain,
    gated: list[DbMappingFinding],
    owner: str,
) -> None:
    """Inline an @Embeddable's columns. Attribute overrides win by full symbol."""
    embeddable = item.declared_type
    rows = embeddables.get(embeddable, [])
    if not rows:
        return
    for attr, column, declared in rows:
        override = next(
            (
                cand
                for cand in gated
                if cand.kind is DbMappingKind.ENTITY_COLUMN
                and cand.strategy == "override"
                and cand.symbol == f"{item.symbol}.{attr}"
            ),
            None,
        )
        if override is not None and override.column:
            resolved = override.column
        else:
            resolved = column or _physical(attr, False, chain)
        if resolved and resolved not in columns:
            columns[resolved] = ColumnSchema(name=resolved, data_type=declared or "unknown")


def _resolve_reference(
    item: DbMappingFinding,
    declared_resolved: dict[str, str],
    by_class: dict[str, str],
    chain: NamingChain,
) -> str | None:
    """Association target to a table name. Class map, declared map, else chain."""
    if not item.referenced_table:
        return None
    if item.referenced_table in by_class:
        return by_class[item.referenced_table]
    if item.referenced_table in declared_resolved:
        return declared_resolved[item.referenced_table]
    return _physical(item.referenced_table, False, chain)


def _join_table_hubs(
    gated: list[DbMappingFinding],
    entity_tables: dict[str, str],
    declared_resolved: dict[str, str],
    by_class: dict[str, str],
    chain: NamingChain,
    datasource_id: str,
    unknowns: list[str],
) -> list[TableSchema]:
    """Join-table groups into link hubs with edges to both sides."""
    groups: dict[tuple[str, str], list[DbMappingFinding]] = {}
    for item in gated:
        if item.kind is not DbMappingKind.JOIN_TABLE:
            continue
        groups.setdefault((item.symbol, item.table), []).append(item)
    hubs: list[TableSchema] = []
    for (symbol, table), rows in groups.items():
        owner_class = symbol.rsplit(".", 1)[0] if "." in symbol else symbol
        attr = symbol.rsplit(".", 1)[-1]
        owning_table = entity_tables.get(owner_class, "")
        if not table:
            target_class = ""
            for row in rows:
                if row.declared_type and ">" in row.declared_type:
                    target_class = row.declared_type.split(">", 1)[1]
                    break
            if rows and all(row.referenced_table in ("", owning_table) for row in rows):
                table = f"{owner_class}_{attr}"
            elif target_class:
                table = f"{owner_class}_{target_class}"
            else:
                unknowns.append(symbol)
                continue
        hub_name = _physical(table, False, chain)
        columns: dict[str, ColumnSchema] = {}
        foreign: list[ForeignKeyRef] = []
        for row in rows:
            local = row.column or _physical(f"{attr}_id", False, chain)
            if local not in columns:
                columns[local] = ColumnSchema(name=local, data_type="unknown")
            ref = row.referenced_table or None
            if ref is None:
                continue
            if ref in by_class:
                resolved = by_class[ref]
            elif ref in declared_resolved:
                resolved = declared_resolved[ref]
            else:
                resolved = _physical(ref, False, chain)
            foreign.append(
                ForeignKeyRef(
                    columns=(local,),
                    ref_table=resolved,
                    ref_columns=(row.referenced_column,) if row.referenced_column else (),
                )
            )
        hubs.append(
            TableSchema(
                table_ref=TableRef(datasource_id=datasource_id, table_name=hub_name),
                columns=tuple(columns[name] for name in sorted(columns)),
                primary_key=(),
                foreign_keys=tuple(foreign),
            )
        )
    return hubs


def _secondary_hubs(
    gated: list[DbMappingFinding],
    entity_tables: dict[str, str],
    pk_columns: dict[str, list[str]],
    chain: NamingChain,
    datasource_id: str,
) -> list[TableSchema]:
    """Named secondary tables into hubs joined to their primary on the PK."""
    hubs: list[TableSchema] = []
    for item in gated:
        if item.kind is not DbMappingKind.SECONDARY_TABLE or not item.table:
            continue
        owner_class = item.symbol
        primary_table = item.referenced_table or entity_tables.get(owner_class, "")
        pks = pk_columns.get(owner_class, [])
        schema_name = item.schema_name or None
        if schema_name:
            schema_name = _physical(schema_name, False, chain)
        hubs.append(
            TableSchema(
                table_ref=TableRef(
                    datasource_id=datasource_id,
                    schema_name=schema_name,
                    table_name=_physical(item.table, False, chain),
                ),
                columns=(),
                primary_key=(),
                foreign_keys=(
                    tuple(
                        ForeignKeyRef(columns=(pk,), ref_table=primary_table, ref_columns=(pk,))
                        for pk in pks
                        if primary_table
                    )
                ),
            )
        )
    return hubs


__all__ = [
    "EntityBindingRequest",
    "EntityBindingResult",
    "NamingChain",
    "bind_entity_tables",
    "detect_naming",
]
