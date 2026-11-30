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
_ATTR_RE = re.compile(r"(\w+)\s*=\s*(?:\"([^\"]*)\"|([\w.]+))")
_JOIN_COLUMN_RE = re.compile(r"@JoinColumn\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
_COLUMN_BLOCK_RE = re.compile(r"@Column\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
_OVERRIDE_RE = re.compile(r"@AttributeOverride\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
_SECONDARY_TABLE_RE = re.compile(r"@SecondaryTable\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
_FIELD_RE = re.compile(
    r"^\s*(?:private|protected|public)?\s*(?:static\s+|final\s+|transient\s+)*"
    r"([\w<>\[\].?]+)\s+(\w+)\s*(?:=|;)"
)
_ASSOCIATION_NAMES = frozenset({"ManyToOne", "OneToOne", "OneToMany", "ManyToMany"})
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
    """Preserve every qualified identifier segment in a table reference."""
    return ".".join(part.strip().strip("\"'`") for part in name.split("."))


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


def _strip_strings(text: str) -> str:
    """Blank string literals so paren counting never trips on their contents."""
    return _STRING_RE.sub('""', text)


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Join multi-line annotation blocks. One (line, text) per logical line.

    Only annotation-led blocks accumulate; every other line passes through
    unchanged with its own number, so class, field, and call matching keep
    their existing semantics. Coordinates stay 1-based on the first line.
    """
    out: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 0
    depth = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        chunk = raw.strip()
        if not buf and not chunk.startswith("@"):
            out.append((number, raw))
            continue
        if not buf:
            start = number
        buf.append(chunk)
        bare = _strip_strings(chunk)
        depth += bare.count("(") - bare.count(")")
        if depth <= 0:
            out.append((start, " ".join(buf)))
            buf = []
            depth = 0
    if buf:
        out.append((start, " ".join(buf)))
    return out


def _anno_attrs(args: str | None) -> dict[str, str]:
    """Top-level key=value pairs of one annotation argument string."""
    found: dict[str, str] = {}
    if not args:
        return found
    for match in _ATTR_RE.finditer(args):
        value = match.group(2) if match.group(2) is not None else match.group(3)
        found.setdefault(match.group(1), value.strip())
    return found


def _last_segment(dotted: str) -> str:
    """Unqualified tail of a dotted segment, quotes stripped."""
    return dotted.rsplit(".", 1)[-1].strip().strip("\"'`")


def _split_quoted(raw: str) -> tuple[str, bool]:
    """Name plus quoted flag. Quoted identifiers bypass physical naming."""
    text = (raw or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in '"`':
        return text[1:-1], True
    return text, False


def _join_column_chunks(args: str | None, key: str) -> list[str]:
    """Each @JoinColumn argument block under a joinColumns-style key."""
    if not args:
        return []
    marker = re.search(rf"(?<![\w]){key}\s*=", args)
    if marker is None:
        return []
    rest = args[marker.end() :].lstrip()
    if rest.startswith("{"):
        depth = 0
        for index, char in enumerate(rest):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    rest = rest[1:index]
                    break
        return [match.group(1) for match in _JOIN_COLUMN_RE.finditer(rest)]
    first = _JOIN_COLUMN_RE.search(rest)
    return [first.group(1)] if first is not None else []


def _entity_of_type(field_type: str) -> str:
    """Target entity of a declared field type. Collections yield their element."""
    inner = field_type
    if "<" in inner and ">" in inner:
        inner = inner.split("<", 1)[1].rsplit(">", 1)[0].split(",", 1)[0]
    inner = inner.split("?", 1)[0].split(" extends ", 1)[0].split(" super ", 1)[0]
    return inner.strip().rsplit(".", 1)[-1].rstrip("[]").strip()


_XML_ATTRS_RE = re.compile(r'(\w[\w.-]*)\s*=\s*"([^"]*)"')
_ORM_ENTITY_RE = re.compile(r"<entity(\s[^>]*)?>(.*?)</entity\s*>", re.DOTALL)
_ORM_TABLE_RE = re.compile(r"<table\b([^>]*?)/?>", re.DOTALL)
_ORM_ID_RE = re.compile(r"<id(\s[^>]*)?>(.*?)</id\s*>", re.DOTALL)
_ORM_BASIC_RE = re.compile(r"<basic(\s[^>]*)?>(.*?)</basic\s*>", re.DOTALL)
_ORM_MANY_TO_ONE_RE = re.compile(r"<many-to-one\b([^>]*?)>(.*?)</many-to-one\s*>", re.DOTALL)
_ORM_JOIN_COLUMN_RE = re.compile(r"<join-column\b([^>]*?)/?>", re.DOTALL)
_ORM_JOIN_TABLE_RE = re.compile(r"<join-table\b([^>]*?)>(.*?)</join-table\s*>", re.DOTALL)
_ORM_NAMED_QUERY_RE = re.compile(
    r"<named-(?:native-)?query\b([^>]*?)>(.*?)</named-(?:native-)?query\s*>", re.DOTALL
)
_ORM_QUERY_TEXT_RE = re.compile(r"<query\s*>(.*?)</query\s*>", re.DOTALL)
_ORM_INHERITANCE_RE = re.compile(r"<inheritance\b([^>]*?)/?>", re.DOTALL)
_ORM_SECONDARY_TABLE_RE = re.compile(r"<secondary-table\b([^>]*?)/?>", re.DOTALL)
_ORM_COLUMN_RE = re.compile(r"<column\b([^>]*?)/?>", re.DOTALL)
_HBM_CLASS_RE = re.compile(r"<class(\s[^>]*)?>(.*?)</class\s*>", re.DOTALL)
_HBM_ID_RE = re.compile(r"<id(\s[^>]*)?>(.*?)</id\s*>", re.DOTALL)
_HBM_PROPERTY_RE = re.compile(r"<property(\s[^>]*)?>(.*?)</property\s*>", re.DOTALL)
_HBM_MANY_TO_ONE_RE = re.compile(r"<many-to-one\b([^>]*?)>(.*?)</many-to-one\s*>", re.DOTALL)
_HBM_JOIN_RE = re.compile(r"<join\b([^>]*?)>(.*?)</join\s*>", re.DOTALL)
_HBM_SUBCLASS_RE = re.compile(r"<(joined-subclass|subclass|union-subclass)\b([^>]*?)/?>")
_MAPPING_FILE_RE = re.compile(r"<mapping-file\s*>(.*?)</mapping-file\s*>", re.DOTALL)
_MAPPING_CLASS_RE = re.compile(r"<class\s*>(.*?)</class\s*>", re.DOTALL)


def _xml_attrs(tag: str) -> dict[str, str]:
    """Attribute map of one XML open tag. First value per name wins."""
    found: dict[str, str] = {}
    for match in _XML_ATTRS_RE.finditer(tag):
        found.setdefault(match.group(1), match.group(2).strip())
    return found


def _first_tag_attrs(pattern: re.Pattern[str], text: str) -> dict[str, str]:
    """Attribute map of the first matching XML tag, or empty when absent."""
    match = pattern.search(text)
    return _xml_attrs(match.group(1)) if match is not None else {}


def _xml_line(text: str, at: int) -> int:
    """1-based line of an offset, for descriptor coordinates."""
    return text.count("\n", 0, at) + 1


def _extract_orm(
    path: str, text: str, findings: list[DbMappingFinding], unknowns: list[str]
) -> None:
    """JPA orm.xml entity mappings as declared findings."""
    for entity in _ORM_ENTITY_RE.finditer(text):
        head = _xml_attrs(entity.group(1) or "")
        class_name = _last_segment(head.get("class", ""))
        if not class_name:
            continue
        number = _xml_line(text, entity.start())
        table_attrs = _first_tag_attrs(_ORM_TABLE_RE, entity.group(2))
        table = table_attrs.get("name", "") or class_name
        findings.append(
            DbMappingFinding(
                kind=DbMappingKind.ENTITY_TABLE,
                table=_table_of(table),
                schema_name=table_attrs.get("schema", ""),
                catalog=table_attrs.get("catalog", ""),
                symbol=class_name,
                path=path,
                line=number,
            )
        )
        body = entity.group(2)
        for id_block in _ORM_ID_RE.finditer(body):
            id_attrs = _xml_attrs(id_block.group(1) or "")
            col = _first_tag_attrs(_ORM_COLUMN_RE, id_block.group(2))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.ENTITY_ID,
                    table=_table_of(table),
                    column=col.get("name", ""),
                    symbol=f"{class_name}.{id_attrs.get('name', '')}",
                    path=path,
                    line=_xml_line(text, id_block.start()),
                )
            )
        for basic in _ORM_BASIC_RE.finditer(body):
            basic_attrs = _xml_attrs(basic.group(1) or "")
            col = _first_tag_attrs(_ORM_COLUMN_RE, basic.group(2))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.ENTITY_COLUMN,
                    table=_table_of(table),
                    column=col.get("name", ""),
                    symbol=f"{class_name}.{basic_attrs.get('name', '')}",
                    path=path,
                    line=_xml_line(text, basic.start()),
                )
            )
        for rel in _ORM_MANY_TO_ONE_RE.finditer(body):
            rel_attrs = _xml_attrs(rel.group(1))
            target = _last_segment(rel_attrs.get("target-entity", ""))
            join_attrs = _first_tag_attrs(_ORM_JOIN_COLUMN_RE, rel.group(2))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.JOIN_COLUMN,
                    table=_table_of(table),
                    column=join_attrs.get("name", ""),
                    referenced_table=target,
                    referenced_column=join_attrs.get("referenced-column-name", ""),
                    symbol=f"{class_name}.{rel_attrs.get('name', '')}",
                    path=path,
                    line=_xml_line(text, rel.start()),
                )
            )
            if not target:
                unknowns.append(f"{class_name}.{rel_attrs.get('name', '')}")
        for join_block in _ORM_JOIN_TABLE_RE.finditer(body):
            join_attrs = _xml_attrs(join_block.group(1))
            join_body = join_block.group(2)
            for col_match in _ORM_JOIN_COLUMN_RE.finditer(join_body):
                col_attrs = _xml_attrs(col_match.group(1))
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.JOIN_TABLE,
                        table=_table_of(join_attrs.get("name", "")),
                        column=col_attrs.get("name", ""),
                        referenced_table=_table_of(table),
                        referenced_column=col_attrs.get("referenced-column-name", ""),
                        symbol=class_name,
                        path=path,
                        line=_xml_line(text, col_match.start()),
                    )
                )
        for inherit in _ORM_INHERITANCE_RE.finditer(body):
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.INHERITANCE,
                    table=_table_of(table),
                    strategy=_last_segment(_xml_attrs(inherit.group(1)).get("strategy", "")),
                    symbol=class_name,
                    path=path,
                    line=_xml_line(text, inherit.start()),
                )
            )
        for sec in _ORM_SECONDARY_TABLE_RE.finditer(body):
            sec_attrs = _xml_attrs(sec.group(1))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.SECONDARY_TABLE,
                    table=_table_of(sec_attrs.get("name", "")),
                    schema_name=sec_attrs.get("schema", ""),
                    catalog=sec_attrs.get("catalog", ""),
                    referenced_table=_table_of(table),
                    symbol=class_name,
                    path=path,
                    line=_xml_line(text, sec.start()),
                )
            )
        for query in _ORM_NAMED_QUERY_RE.finditer(body):
            query_attrs = _xml_attrs(query.group(1))
            query_text = _ORM_QUERY_TEXT_RE.search(query.group(2))
            statement = " ".join((query_text.group(1) if query_text else "").split())
            table = _sql_table(statement) if statement else ""
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.MAPPER_STATEMENT,
                    table=table,
                    symbol=query_attrs.get("name", class_name),
                    path=path,
                    line=_xml_line(text, query.start()),
                )
            )
            if table == "":
                unknowns.append(query_attrs.get("name", class_name))


def _extract_hbm(
    path: str, text: str, findings: list[DbMappingFinding], unknowns: list[str]
) -> None:
    """Hibernate .hbm.xml class mappings as declared findings."""
    for cls in _HBM_CLASS_RE.finditer(text):
        head = _xml_attrs(cls.group(1) or "")
        class_name = _last_segment(head.get("name", ""))
        if not class_name:
            continue
        number = _xml_line(text, cls.start())
        table = head.get("table", "") or class_name
        findings.append(
            DbMappingFinding(
                kind=DbMappingKind.ENTITY_TABLE,
                table=_table_of(table),
                schema_name=head.get("schema", ""),
                catalog=head.get("catalog", ""),
                symbol=class_name,
                path=path,
                line=number,
            )
        )
        body = cls.group(2)
        for id_block in _HBM_ID_RE.finditer(body):
            id_attrs = _xml_attrs(id_block.group(1) or "")
            col = _first_tag_attrs(_ORM_COLUMN_RE, id_block.group(2))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.ENTITY_ID,
                    table=_table_of(table),
                    column=col.get("name", ""),
                    symbol=f"{class_name}.{id_attrs.get('name', '')}",
                    path=path,
                    line=_xml_line(text, id_block.start()),
                )
            )
        for prop in _HBM_PROPERTY_RE.finditer(body):
            prop_attrs = _xml_attrs(prop.group(1) or "")
            col = _first_tag_attrs(_ORM_COLUMN_RE, prop.group(2))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.ENTITY_COLUMN,
                    table=_table_of(table),
                    column=col.get("name", ""),
                    symbol=f"{class_name}.{prop_attrs.get('name', '')}",
                    path=path,
                    line=_xml_line(text, prop.start()),
                )
            )
        for rel in _HBM_MANY_TO_ONE_RE.finditer(body):
            rel_attrs = _xml_attrs(rel.group(1))
            target = _last_segment(rel_attrs.get("class", ""))
            col = _first_tag_attrs(_ORM_COLUMN_RE, rel.group(2))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.JOIN_COLUMN,
                    table=_table_of(table),
                    column=rel_attrs.get("column", "") or col.get("name", ""),
                    referenced_table=target,
                    symbol=f"{class_name}.{rel_attrs.get('name', '')}",
                    path=path,
                    line=_xml_line(text, rel.start()),
                )
            )
            if not target:
                unknowns.append(f"{class_name}.{rel_attrs.get('name', '')}")
        for join in _HBM_JOIN_RE.finditer(body):
            join_attrs = _xml_attrs(join.group(1))
            join_table = join_attrs.get("table", "")
            if join_table:
                for col_match in _ORM_COLUMN_RE.finditer(join.group(2)):
                    findings.append(
                        DbMappingFinding(
                            kind=DbMappingKind.JOIN_TABLE,
                            table=_table_of(join_table),
                            column=_xml_attrs(col_match.group(1)).get("name", ""),
                            referenced_table=_table_of(table),
                            symbol=class_name,
                            path=path,
                            line=_xml_line(text, col_match.start()),
                        )
                    )
            else:
                unknowns.append(f"{class_name}.join")
        for sub in _HBM_SUBCLASS_RE.finditer(body):
            sub_attrs = _xml_attrs(sub.group(2))
            strategy = {
                "joined-subclass": "JOINED",
                "subclass": "SINGLE_TABLE",
                "union-subclass": "TABLE_PER_CLASS",
            }.get(sub.group(1), "")
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.INHERITANCE,
                    table=_table_of(table),
                    strategy=strategy,
                    symbol=_last_segment(sub_attrs.get("name", class_name)),
                    path=path,
                    line=_xml_line(text, sub.start()),
                )
            )


def _extract_xml(path: str, text: str) -> tuple[list[DbMappingFinding], list[str]]:
    """Mapper statements and persistence units from XML descriptors."""
    findings: list[DbMappingFinding] = []
    unknowns: list[str] = []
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
        for match in _MAPPING_FILE_RE.finditer(text):
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.PERSISTENCE_UNIT,
                    symbol=match.group(1).strip(),
                    path=path,
                    line=text.count("\n", 0, match.start()) + 1,
                )
            )
        return findings, unknowns
    if lowered.endswith("orm.xml"):
        _extract_orm(path, text, findings, unknowns)
        return findings, unknowns
    if lowered.endswith(".hbm.xml"):
        _extract_hbm(path, text, findings, unknowns)
        return findings, unknowns
    if not (lowered.endswith("mapper.xml") or "mapper" in lowered.rsplit("/", 1)[-1]):
        return findings, unknowns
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
    current_embeddable = ""
    current_method = ""
    for number, raw_line in _logical_lines(text):
        line = raw_line.strip()
        annotation = _ANNOTATION_RE.match(raw_line)
        if annotation is not None:
            pending.append((annotation.group(1), annotation.group(2)))
            continue
        class_match = _CLASS_RE.match(raw_line)
        if class_match is not None:
            current_class = class_match.group(1)
            current_table = ""
            current_embeddable = ""
            current_method = ""
            names = {name for name, _ in pending}
            attr_map = {name: _anno_attrs(args) for name, args in pending}
            if "Entity" in names:
                table_attrs = attr_map.get("Table", {})
                entity_attrs = attr_map.get("Entity", {})
                table_arg = table_attrs.get("name", "")
                entity_name = entity_attrs.get("name", "")
                raw_name = table_arg or entity_name or current_class
                bare_name, quoted = _split_quoted(raw_name)
                if table_arg:
                    current_table = _table_of(bare_name)
                else:
                    current_table = entity_name or current_class
                entity_tables[current_class] = current_table
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.ENTITY_TABLE,
                        table=current_table,
                        schema_name=table_attrs.get("schema", ""),
                        catalog=table_attrs.get("catalog", ""),
                        strategy="quoted" if quoted and table_arg else "",
                        symbol=current_class,
                        path=path,
                        line=number,
                    )
                )
            elif "Embeddable" in names:
                current_embeddable = current_class
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.EMBEDDABLE,
                        symbol=current_class,
                        path=path,
                        line=number,
                    )
                )
            for entry_name, entry_args in pending:
                if entry_name in ("SecondaryTable", "SecondaryTables"):
                    blocks = [entry_args or ""]
                    if entry_name == "SecondaryTables":
                        blocks = [
                            match.group(1)
                            for match in _SECONDARY_TABLE_RE.finditer(entry_args or "")
                        ]
                    for block in blocks:
                        sec_attrs = _anno_attrs(block)
                        sec_name = sec_attrs.get("name", "")
                        findings.append(
                            DbMappingFinding(
                                kind=DbMappingKind.SECONDARY_TABLE,
                                table=_table_of(sec_name) if sec_name else "",
                                schema_name=sec_attrs.get("schema", ""),
                                catalog=sec_attrs.get("catalog", ""),
                                referenced_table=current_table,
                                symbol=current_class,
                                path=path,
                                line=number,
                            )
                        )
                elif entry_name == "Inheritance":
                    strategy = _last_segment(_anno_attrs(entry_args).get("strategy", ""))
                    findings.append(
                        DbMappingFinding(
                            kind=DbMappingKind.INHERITANCE,
                            table=current_table,
                            strategy=strategy,
                            symbol=current_class,
                            path=path,
                            line=number,
                        )
                    )
                elif entry_name == "MappedSuperclass":
                    findings.append(
                        DbMappingFinding(
                            kind=DbMappingKind.INHERITANCE,
                            strategy="mapped-superclass",
                            symbol=current_class,
                            path=path,
                            line=number,
                        )
                    )
                elif entry_name in ("NamedQuery", "NamedNativeQuery"):
                    query_attrs = _anno_attrs(entry_args)
                    query_text = query_attrs.get("query", "") or query_attrs.get("value", "")
                    query_name = query_attrs.get("name", current_class)
                    query_table = _sql_table(query_text) if query_text else ""
                    resolved = entity_tables.get(query_table, "") if query_table else ""
                    if query_table and not query_table[0].isupper():
                        resolved = query_table
                    findings.append(
                        DbMappingFinding(
                            kind=DbMappingKind.MAPPER_STATEMENT,
                            table=resolved,
                            symbol=query_name,
                            path=path,
                            line=number,
                        )
                    )
                    if query_table and not resolved:
                        unknowns.append(query_name)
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
            field_type, field_name = field_match.group(1), field_match.group(2)
            symbol = f"{current_class}.{field_name}"
            names = {name for name, _ in pending}
            attr_map = {name: _anno_attrs(args) for name, args in pending}
            if "Transient" in names or re.search(r"\b(static|transient)\b", raw_line):
                pending = []
                continue
            assoc = names & _ASSOCIATION_NAMES
            if not assoc and "JoinColumn" in names:
                assoc = {"JoinColumn"}
            explicit_assoc = bool(names & _ASSOCIATION_NAMES)
            if "Id" in names or "EmbeddedId" in names:
                col_attrs = attr_map.get("Column", {})
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.ENTITY_ID,
                        table=current_table,
                        column=col_attrs.get("name", ""),
                        declared_type=field_type,
                        strategy="embedded-id" if "EmbeddedId" in names else "",
                        symbol=symbol,
                        path=path,
                        line=number,
                    )
                )
            if assoc:
                target = _entity_of_type(field_type)
                target_table = entity_tables.get(target, "")
                join_tables = [args for pname, args in pending if pname == "JoinTable"]
                if join_tables:
                    for jt_args in join_tables:
                        jt_attrs = _anno_attrs(jt_args)
                        jt_raw = jt_attrs.get("name", "")
                        jt_name = _table_of(jt_raw) if jt_raw else ""
                        for side, side_table in (
                            ("joinColumns", current_table),
                            ("inverseJoinColumns", target_table),
                        ):
                            for chunk in _join_column_chunks(jt_args, side):
                                chunk_attrs = _anno_attrs(chunk)
                                findings.append(
                                    DbMappingFinding(
                                        kind=DbMappingKind.JOIN_TABLE,
                                        table=jt_name,
                                        column=chunk_attrs.get("name", ""),
                                        referenced_table=side_table,
                                        referenced_column=chunk_attrs.get(
                                            "referencedColumnName", ""
                                        ),
                                        declared_type=f"{current_class}>{target}",
                                        symbol=symbol,
                                        path=path,
                                        line=number,
                                    )
                                )
                    if explicit_assoc and not target_table:
                        unknowns.append(symbol)
                else:
                    join_attrs = attr_map.get("JoinColumn", {})
                    findings.append(
                        DbMappingFinding(
                            kind=DbMappingKind.JOIN_COLUMN,
                            table=current_table,
                            column=join_attrs.get("name", ""),
                            referenced_table=target_table,
                            referenced_column=join_attrs.get("referencedColumnName", ""),
                            symbol=symbol,
                            path=path,
                            line=number,
                        )
                    )
                    if explicit_assoc and not target_table:
                        unknowns.append(symbol)
            elif "ElementCollection" in names:
                coll_attrs = attr_map.get("CollectionTable", {})
                coll_raw = coll_attrs.get("name", "")
                col_attrs = attr_map.get("Column", {})
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.JOIN_TABLE,
                        table=_table_of(coll_raw) if coll_raw else "",
                        column=col_attrs.get("name", ""),
                        referenced_table=current_table,
                        declared_type=current_class,
                        symbol=symbol,
                        path=path,
                        line=number,
                    )
                )
            elif "Column" in names:
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.ENTITY_COLUMN,
                        table=current_table,
                        column=attr_map["Column"].get("name", ""),
                        declared_type=field_type,
                        symbol=symbol,
                        path=path,
                        line=number,
                    )
                )
            elif "Embedded" in names:
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.ENTITY_COLUMN,
                        table=current_table,
                        declared_type=_entity_of_type(field_type),
                        strategy="embedded",
                        symbol=symbol,
                        path=path,
                        line=number,
                    )
                )
                for entry_name, entry_args in pending:
                    if entry_name in ("AttributeOverride", "AttributeOverrides"):
                        for over in _OVERRIDE_RE.finditer(entry_args or ""):
                            over_attrs = _anno_attrs(over.group(1))
                            over_col = ""
                            col_block = _COLUMN_BLOCK_RE.search(over.group(0))
                            if col_block is not None:
                                over_col = _anno_attrs(col_block.group(1)).get("name", "")
                            findings.append(
                                DbMappingFinding(
                                    kind=DbMappingKind.ENTITY_COLUMN,
                                    table=current_table,
                                    column=over_col,
                                    strategy="override",
                                    symbol=f"{symbol}.{over_attrs.get('name', '')}",
                                    path=path,
                                    line=number,
                                )
                            )
            elif current_table or current_embeddable:
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.ENTITY_COLUMN,
                        table=current_table,
                        declared_type=field_type,
                        symbol=symbol,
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
    for _, raw_line in _logical_lines(text):
        annotation = _ANNOTATION_RE.match(raw_line)
        if annotation is not None:
            pending.append((annotation.group(1), annotation.group(2)))
            continue
        class_match = _CLASS_RE.match(raw_line)
        if class_match is not None:
            names = {name for name, _ in pending}
            if "Entity" in names:
                table_arg = ""
                entity_arg = ""
                for name, args in pending:
                    if name == "Table" and args:
                        arg_match = _NAME_ARG_RE.search(args)
                        if arg_match is not None:
                            table_arg = arg_match.group(1)
                    if name == "Entity" and args:
                        arg_match = _NAME_ARG_RE.search(args)
                        if arg_match is not None:
                            entity_arg = arg_match.group(1)
                entities[class_match.group(1)] = (
                    _table_of(table_arg) if table_arg else (entity_arg or class_match.group(1))
                )
            pending = []
            continue
        line = raw_line.strip()
        if line.startswith("import ") or line.startswith("package "):
            pending = []
            continue
        if line and not line.startswith("@"):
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
        "embeddable",
        "entity-column",
        "entity-id",
        "entity-table",
        "inheritance",
        "join-column",
        "join-table",
        "manager-query",
        "mapper-statement",
        "migration-table",
        "persistence-unit",
        "repository-table",
        "secondary-table",
        "template-sql",
    ),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
