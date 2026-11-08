"""Java database-mapping extraction. Declarations only, never a guess.

Reads one file at a time with line scans: persistence annotations bind
classes and fields to tables and columns, repository interfaces link through
their entity type argument, template and manager calls contribute literal
SQL only, mapper XML contributes namespaced statements, persistence units
name the unit, migration paths are recorded as gaps for the DDL catalog.
Dynamic SQL and unresolved repositories land in unknown_tables with the
declaring symbol, never a guessed table.

Example: `@Entity @Table(name = "orders") class Order` binds Order to
orders; `interface OrderRepo extends JpaRepository<Order, Long>` resolves
through that binding; anything else stays explicit.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.capabilities import CapabilityDescriptor
from inquest.code_intel.db_mapping import DbMappingFinding, DbMappingKind

_MAX_DOC_CHARS = 200000
"""Oversized documents are skipped, never truncated mid-declaration."""

_CLASS_RE = re.compile(
    r"^\s*(?:public\s+|protected\s+|private\s+|abstract\s+|final\s+|sealed\s+)*"
    r"(?:class|interface|enum|record)\s+(\w+)"
)
_INTERFACE_EXTENDS_RE = re.compile(r"interface\s+(\w+)\s+extends\s+([\w.]+)\s*(?:<([^>]*)>)?")
_REPOSITORY_BASES = frozenset({"JpaRepository", "CrudRepository", "PagingAndSortingRepository"})
_ANNOTATION_RE = re.compile(r"^\s*@(\w+)(?:\((.*)\))?\s*$")
_NAME_ARG_RE = re.compile(r"name\s*=\s*\"([^\"]+)\"")
_FIELD_RE = re.compile(
    r"^\s*(?:private|protected|public)?\s*(?:static\s+|final\s+|transient\s+)*"
    r"[\w<>\[\].?]+\s+(\w+)\s*(?:=|;)"
)
_METHOD_RE = re.compile(
    r"^\s*(?:public|protected|private|static|final|synchronized|native|\s)+"
    r"[\w<>\[\].?]+\s+(\w+)\s*\("
)
_STRING_RE = re.compile(r"\"((?:[^\"\\]|\\.)*)\"")
_SQL_CALL_RE = re.compile(
    r"(jdbcTemplate\.\w+|queryFor\w+|createQuery|createNativeQuery|@Query)\s*\("
)
_SQL_START = re.compile(r"^\s*\(?\s*(select|insert|update|delete)\b", re.IGNORECASE)
_SQL_FROM = re.compile(r"\bfrom\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE)
_SQL_INTO = re.compile(r"\binto\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE)
_SQL_UPDATE = re.compile(
    r"^\s*\(?\s*update\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE
)
_STATEMENT_OPEN_RE = re.compile(r"<(select|insert|update|delete)\b([^>]*)>", re.IGNORECASE)
_STATEMENT_ID_RE = re.compile(r"\bid\s*=\s*\"([^\"]+)\"")
_NAMESPACE_RE = re.compile(r"namespace\s*=\s*\"([^\"]+)\"")
_PERSISTENCE_UNIT_RE = re.compile(r"<persistence-unit\b[^>]*\bname\s*=\s*\"([^\"]+)\"")
_MIGRATION_VERSION_RE = re.compile(r"^V\d*__.*\.sql$", re.IGNORECASE)


class JavaDbMappingDocument(BaseModel):
    """One Java source file for mapping extraction."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")


class JavaDbMappingRequest(BaseModel):
    """Extract declared mappings over these documents."""

    model_config = ConfigDict(frozen=True)

    documents: list[JavaDbMappingDocument] = Field(default_factory=list)


class JavaDbMappingResult(BaseModel):
    """Findings plus explicit unknowns. Absence stays distinguishable."""

    model_config = ConfigDict(frozen=True)

    findings: list[DbMappingFinding] = Field(default_factory=list)
    unknown_tables: list[str] = Field(default_factory=list)


def _table_of(name: str) -> str:
    """Last dotted segment of a qualified table reference."""
    return name.rsplit(".", 1)[-1].strip().strip("\"'`")


def _sql_table(literal: str) -> str:
    """Table named by a literal statement, or empty when none is named."""
    if not _SQL_START.match(literal):
        return ""
    upper = literal.strip()[:12].upper()
    if upper.startswith("UPDATE"):
        match = _SQL_UPDATE.match(literal)
        return _table_of(match.group(1)) if match else ""
    match = _SQL_INTO.search(literal)
    if "INTO" in literal.upper() and match is not None:
        return _table_of(match.group(1))
    match = _SQL_FROM.search(literal)
    return _table_of(match.group(1)) if match is not None else ""


def _is_migration(path: str) -> bool:
    """Migration-shaped paths belong to the DDL catalog, recorded here as gaps."""
    lowered = path.lower()
    if "/db/migration/" in lowered or "/flyway/" in lowered or "/liquibase/" in lowered:
        return True
    return bool(_MIGRATION_VERSION_RE.match(lowered.rsplit("/", 1)[-1]))


def _extract_xml(path: str, text: str) -> tuple[list[DbMappingFinding], list[str]]:
    """Mapper statements and persistence units from XML descriptors."""
    findings: list[DbMappingFinding] = []
    lowered = path.lower()
    if lowered.endswith("persistence.xml"):
        for match in _PERSISTENCE_UNIT_RE.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.PERSISTENCE_UNIT,
                    symbol=match.group(1),
                    path=path,
                    line=line,
                )
            )
        return findings, []
    if not (lowered.endswith("mapper.xml") or "mapper" in lowered.rsplit("/", 1)[-1]):
        return findings, []
    namespace = ""
    namespace_match = _NAMESPACE_RE.search(text)
    if namespace_match is not None:
        namespace = namespace_match.group(1)
    for match in _STATEMENT_OPEN_RE.finditer(text):
        body_start = match.end()
        close = text.find("</", body_start)
        body = text[body_start:] if close == -1 else text[body_start:close]
        body_text = re.sub(r"<[^>]*>", " ", body)
        statement = " ".join(body_text.split())
        table = _sql_table(statement) if statement else ""
        if table == "" and not _SQL_START.match(statement.strip()):
            continue
        statement_id = _STATEMENT_ID_RE.search(match.group(2))
        name = statement_id.group(1) if statement_id else match.group(1)
        symbol = f"{namespace}.{name}" if namespace else name
        line = text.count("\n", 0, match.start()) + 1
        findings.append(
            DbMappingFinding(
                kind=DbMappingKind.MAPPER_STATEMENT,
                table=table,
                symbol=symbol,
                path=path,
                line=line,
            )
        )
    return findings, []


def _extract_source(
    path: str, text: str, entity_tables: dict[str, str]
) -> tuple[list[DbMappingFinding], list[str]]:
    """Annotations, repositories, and literal SQL from one Java source file."""
    findings: list[DbMappingFinding] = []
    unknowns: list[str] = []
    pending: list[tuple[str, str | None]] = []
    current_class = ""
    current_table = ""
    current_method = ""
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        annotation = _ANNOTATION_RE.match(raw_line)
        if annotation is not None:
            pending.append((annotation.group(1), annotation.group(2)))
            continue
        class_match = _CLASS_RE.match(raw_line)
        if class_match is not None:
            current_class = class_match.group(1)
            current_table = ""
            current_method = ""
            names = {name for name, _ in pending}
            if "Entity" in names:
                table_arg = ""
                for name, args in pending:
                    if name == "Table" and args:
                        arg_match = _NAME_ARG_RE.search(args)
                        if arg_match is not None:
                            table_arg = arg_match.group(1)
                current_table = _table_of(table_arg) if table_arg else current_class
                entity_tables[current_class] = current_table
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.ENTITY_TABLE,
                        table=current_table,
                        symbol=current_class,
                        path=path,
                        line=number,
                    )
                )
            extends = _INTERFACE_EXTENDS_RE.search(line)
            if extends is not None:
                base = extends.group(2).rsplit(".", 1)[-1]
                if base in _REPOSITORY_BASES:
                    entity = (extends.group(3) or "").split(",", 1)[0].strip()
                    entity = entity.rsplit(".", 1)[-1]
                    table = entity_tables.get(entity, "")
                    if table:
                        findings.append(
                            DbMappingFinding(
                                kind=DbMappingKind.REPOSITORY_TABLE,
                                table=table,
                                symbol=extends.group(1),
                                path=path,
                                line=number,
                            )
                        )
                    else:
                        unknowns.append(extends.group(1))
            pending = []
            continue
        if line.startswith("import ") or line.startswith("package "):
            pending = []
            continue
        method_match = _METHOD_RE.match(raw_line)
        if method_match is not None and current_class:
            current_method = method_match.group(1)
        field_match = _FIELD_RE.match(raw_line)
        if field_match is not None and current_class:
            column = ""
            kind: DbMappingKind | None = None
            for name, args in pending:
                if name == "Column" and args:
                    arg_match = _NAME_ARG_RE.search(args)
                    column = arg_match.group(1) if arg_match else field_match.group(1)
                    kind = DbMappingKind.ENTITY_COLUMN
                elif name == "JoinColumn" and args:
                    arg_match = _NAME_ARG_RE.search(args)
                    column = arg_match.group(1) if arg_match else field_match.group(1)
                    kind = DbMappingKind.JOIN_COLUMN
            if kind is not None:
                findings.append(
                    DbMappingFinding(
                        kind=kind,
                        table=current_table,
                        column=column,
                        symbol=f"{current_class}.{field_match.group(1)}",
                        path=path,
                        line=number,
                    )
                )
            pending = []
            continue
        if _SQL_CALL_RE.search(raw_line):
            call_kind = _SQL_CALL_RE.search(raw_line)
            assert call_kind is not None
            call = call_kind.group(1)
            stripped_line = _STRING_RE.sub("", raw_line)
            dynamic = "+" in stripped_line.split("(", 1)[-1]
            literals = _STRING_RE.findall(raw_line)
            shaped = [literal for literal in literals if _SQL_START.match(literal)]
            if dynamic:
                shaped = []
            if shaped:
                table = _sql_table(shaped[0])
                kind = (
                    DbMappingKind.MANAGER_QUERY
                    if call in ("createQuery", "createNativeQuery")
                    else DbMappingKind.TEMPLATE_SQL
                )
                findings.append(
                    DbMappingFinding(
                        kind=kind,
                        table=table,
                        symbol=f"{current_class}.{current_method}"
                        if current_class and current_method
                        else (current_class or path),
                        path=path,
                        line=number,
                    )
                )
                if table == "":
                    unknowns.append(
                        f"{current_class}.{current_method}"
                        if current_class and current_method
                        else (current_class or path)
                    )
            else:
                unknowns.append(
                    f"{current_class}.{current_method}"
                    if current_class and current_method
                    else (current_class or path)
                )
            pending = []
            continue
        if line and not line.startswith("@") and not line.startswith("//"):
            pending = []
    return findings, sorted(set(unknowns))


def _collect_entities(path: str, text: str) -> dict[str, str]:
    """Entity class to table map for one file. First pass; order-independent."""
    entities: dict[str, str] = {}
    pending: list[tuple[str, str | None]] = []
    for raw_line in text.splitlines():
        annotation = _ANNOTATION_RE.match(raw_line)
        if annotation is not None:
            pending.append((annotation.group(1), annotation.group(2)))
            continue
        class_match = _CLASS_RE.match(raw_line)
        if class_match is not None:
            names = {name for name, _ in pending}
            if "Entity" in names:
                table_arg = ""
                for name, args in pending:
                    if name == "Table" and args:
                        arg_match = _NAME_ARG_RE.search(args)
                        if arg_match is not None:
                            table_arg = arg_match.group(1)
                entities[class_match.group(1)] = (
                    _table_of(table_arg) if table_arg else class_match.group(1)
                )
            pending = []
            continue
        line = raw_line.strip()
        if line.startswith("import ") or line.startswith("package "):
            pending = []
            continue
        if line and not line.startswith("@") and not line.startswith("//"):
            pending = []
    return entities


def extract_java_mappings(request: JavaDbMappingRequest) -> JavaDbMappingResult:
    """Extract declared mappings over the corpus. Pure function of inputs."""
    ordered = sorted(request.documents, key=lambda item: item.path)
    entity_tables: dict[str, str] = {}
    for document in ordered:
        if len(document.text) > _MAX_DOC_CHARS:
            continue
        if document.path.lower().endswith(".java"):
            entity_tables.update(_collect_entities(document.path, document.text))
    findings: list[DbMappingFinding] = []
    unknowns: set[str] = set()
    for document in ordered:
        if len(document.text) > _MAX_DOC_CHARS:
            continue
        if _is_migration(document.path):
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.MIGRATION_TABLE,
                    symbol=document.path,
                    path=document.path,
                    line=1,
                )
            )
            unknowns.add(document.path)
            continue
        if document.path.lower().endswith(".xml"):
            file_findings, _ = _extract_xml(document.path, document.text)
            findings.extend(file_findings)
            continue
        if not document.path.lower().endswith(".java"):
            continue
        file_findings, file_unknowns = _extract_source(document.path, document.text, entity_tables)
        findings.extend(file_findings)
        unknowns.update(file_unknowns)
    findings.sort(key=lambda item: (item.path, item.line or 0, item.kind.value, item.table))
    return JavaDbMappingResult(findings=findings, unknown_tables=sorted(unknowns))


__all__ = [
    "JavaDbMappingDocument",
    "JavaDbMappingRequest",
    "JavaDbMappingResult",
    "SUPPORTS",
    "extract_java_mappings",
]


SUPPORTS = CapabilityDescriptor(
    kinds=(
        "entity-column",
        "entity-table",
        "join-column",
        "manager-query",
        "mapper-statement",
        "migration-table",
        "persistence-unit",
        "repository-table",
        "template-sql",
    ),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
