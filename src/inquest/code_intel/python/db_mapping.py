"""Python database-mapping extraction. Declarations only, never a guess.

Reads one file at a time with indent-aware line scans and never imports the
checkout: declarative models bind through ``__tablename__``, Django models
through ``Meta.db_table``, managers and cursors contribute literal SQL only,
engine construction and settings blocks contribute datasource kinds,
migration paths are recorded as gaps for the DDL catalog. Dynamic SQL and
models without a declared table land in unknown_tables with the declaring
symbol, never a guessed table.

Example: ``class Order(Base)`` with ``__tablename__ = "orders"`` binds Order
to orders; ``Order.objects.raw("SELECT ... FROM orders")`` links the manager;
anything else stays explicit.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.capabilities import CapabilityDescriptor
from inquest.code_intel.db_mapping import DbMappingFinding, DbMappingKind

_MAX_DOC_CHARS = 200000
"""Oversized documents are skipped, never truncated mid-declaration."""

_CLASS_RE = re.compile(r"^(\s*)class\s+(\w+)\s*(?:\((.*)\))?\s*:")
_DEF_RE = re.compile(r"^(\s*)def\s+(\w+)\s*\(")
_TABLENAME_RE = re.compile(r"""__tablename__\s*=\s*["']([^"']+)["']""")
_DB_TABLE_RE = re.compile(r"""db_table\s*=\s*["']([^"']+)["']""")
_COLUMN_RE = re.compile(r"^(\s*)(\w+)\s*=\s*(?:mapped_column|Column)\s*\(")
_STRING_RE = re.compile(r""""((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)""")
_RAW_CALL_RE = re.compile(r"\.raw\s*\(")
_EXECUTE_CALL_RE = re.compile(r"\.(execute)\s*\(")
_ENGINE_RE = re.compile(r"""(?:create_engine|create_async_engine)\s*\(\s*["']([^"']+)["']""")
_SETTINGS_URI_RE = re.compile(r"""SQLALCHEMY_DATABASE_URI\s*=\s*["']([^"']+)["']""")
_SETTINGS_ENGINE_RE = re.compile(r"""["']ENGINE["']\s*:\s*["']([^"']+)["']""")
_SQL_START = re.compile(r"^\s*\(?\s*(select|insert|update|delete)\b", re.IGNORECASE)
_SQL_FROM = re.compile(r"\bfrom\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE)
_SQL_INTO = re.compile(r"\binto\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE)
_SQL_UPDATE = re.compile(
    r"^\s*\(?\s*update\s+([A-Za-z_][\w$]*(?:\s*\.\s*[A-Za-z_][\w$]*)*)", re.IGNORECASE
)


class PythonDbMappingDocument(BaseModel):
    """One Python source file for mapping extraction."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")


class PythonDbMappingRequest(BaseModel):
    """Extract declared mappings over these documents."""

    model_config = ConfigDict(frozen=True)

    documents: list[PythonDbMappingDocument] = Field(default_factory=list)


class PythonDbMappingResult(BaseModel):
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
    if literal.strip()[:12].upper().startswith("UPDATE"):
        match = _SQL_UPDATE.match(literal)
        return _table_of(match.group(1)) if match else ""
    match = _SQL_INTO.search(literal)
    if "INTO" in literal.upper() and match is not None:
        return _table_of(match.group(1))
    match = _SQL_FROM.search(literal)
    return _table_of(match.group(1)) if match is not None else ""


def _first_string(line: str) -> str:
    """First quoted value on the line, or empty when the value is computed."""
    match = _STRING_RE.search(line)
    if match is None:
        return ""
    return next(group for group in match.groups() if group is not None)


def _is_migration(path: str) -> bool:
    """Migration-shaped paths belong to the DDL catalog, recorded here as gaps."""
    lowered = path.lower()
    return "alembic/versions/" in lowered or "/migrations/" in lowered


def _emit_call(
    findings: list[DbMappingFinding],
    unknowns: list[str],
    kind: DbMappingKind,
    raw_line: str,
    symbol: str,
    path: str,
    number: int,
) -> None:
    """One literal SQL call site. Concatenated SQL names the symbol as unknown."""
    if "+" in _STRING_RE.sub("", raw_line):
        unknowns.append(symbol)
        return
    literal = _first_string(raw_line)
    if literal and _SQL_START.match(literal):
        findings.append(
            DbMappingFinding(
                kind=kind,
                table=_sql_table(literal),
                symbol=symbol,
                path=path,
                line=number,
            )
        )
        if _sql_table(literal) == "":
            unknowns.append(symbol)
    else:
        unknowns.append(symbol)


def _extract_source(path: str, text: str) -> tuple[list[DbMappingFinding], list[str]]:
    """Models, managers, engines, and settings from one Python source file."""
    findings: list[DbMappingFinding] = []
    unknowns: list[str] = []
    current_class = ""
    class_indent = -1
    current_function = ""
    current_method = ""
    pending_table = ""
    saw_column = False

    def _close_class() -> None:
        """Record a column-bearing model with no declared table as unknown."""
        nonlocal current_class, class_indent, current_method, pending_table, saw_column
        if current_class and saw_column and not pending_table:
            unknowns.append(current_class)
        current_class = ""
        class_indent = -1
        current_method = ""
        pending_table = ""
        saw_column = False

    for number, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if stripped.startswith("@"):
            continue
        class_match = _CLASS_RE.match(raw_line)
        if class_match is not None:
            if class_match.group(2) == "Meta" and current_class:
                continue
            _close_class()
            current_class = class_match.group(2)
            class_indent = len(class_match.group(1))
            continue
        def_match = _DEF_RE.match(raw_line)
        if def_match is not None:
            if current_class and indent > class_indent:
                current_method = def_match.group(2)
            else:
                _close_class()
                current_function = def_match.group(2)
                current_method = ""
            continue
        if current_class and indent <= class_indent:
            _close_class()
        if not current_class:
            engine_match = _ENGINE_RE.search(raw_line)
            if engine_match is not None:
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.ENGINE_URL,
                        symbol=engine_match.group(0)[:64],
                        path=path,
                        line=number,
                    )
                )
                continue
            if _SETTINGS_URI_RE.search(raw_line) or _SETTINGS_ENGINE_RE.search(raw_line):
                findings.append(
                    DbMappingFinding(
                        kind=DbMappingKind.SETTINGS_DATABASE,
                        symbol="settings",
                        path=path,
                        line=number,
                    )
                )
                continue
        if not current_class:
            if _RAW_CALL_RE.search(raw_line):
                _emit_call(
                    findings,
                    unknowns,
                    DbMappingKind.MANAGER_QUERY,
                    raw_line,
                    current_function or path,
                    path,
                    number,
                )
            elif _EXECUTE_CALL_RE.search(raw_line):
                _emit_call(
                    findings,
                    unknowns,
                    DbMappingKind.RAW_SQL,
                    raw_line,
                    current_function or path,
                    path,
                    number,
                )
            continue
        tablename_match = _TABLENAME_RE.search(raw_line)
        if tablename_match is not None:
            pending_table = _table_of(tablename_match.group(1))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.MODEL_TABLE,
                    table=pending_table,
                    symbol=current_class,
                    path=path,
                    line=number,
                )
            )
            continue
        db_table_match = _DB_TABLE_RE.search(raw_line)
        if db_table_match is not None:
            pending_table = _table_of(db_table_match.group(1))
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.MODEL_TABLE,
                    table=pending_table,
                    symbol=current_class,
                    path=path,
                    line=number,
                )
            )
            continue
        column_match = _COLUMN_RE.match(raw_line)
        if column_match is not None:
            saw_column = True
            column = _first_string(raw_line) or column_match.group(2)
            findings.append(
                DbMappingFinding(
                    kind=DbMappingKind.MODEL_COLUMN,
                    table=pending_table,
                    column=column,
                    symbol=f"{current_class}.{column_match.group(2)}",
                    path=path,
                    line=number,
                )
            )
            continue
        if _RAW_CALL_RE.search(raw_line):
            _emit_call(
                findings,
                unknowns,
                DbMappingKind.MANAGER_QUERY,
                raw_line,
                f"{current_class}.{current_method}" if current_method else (current_class or path),
                path,
                number,
            )
            continue
        if _EXECUTE_CALL_RE.search(raw_line):
            _emit_call(
                findings,
                unknowns,
                DbMappingKind.RAW_SQL,
                raw_line,
                f"{current_class}.{current_method}" if current_method else (current_class or path),
                path,
                number,
            )
            continue
    _close_class()
    return findings, sorted(set(unknowns))


def extract_python_mappings(request: PythonDbMappingRequest) -> PythonDbMappingResult:
    """Extract declared mappings over the corpus. Pure function of inputs."""
    findings: list[DbMappingFinding] = []
    unknowns: set[str] = set()
    for document in sorted(request.documents, key=lambda item: item.path):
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
        if not document.path.lower().endswith(".py"):
            continue
        file_findings, file_unknowns = _extract_source(document.path, document.text)
        findings.extend(file_findings)
        unknowns.update(file_unknowns)
    findings.sort(key=lambda item: (item.path, item.line or 0, item.kind.value, item.table))
    return PythonDbMappingResult(findings=findings, unknown_tables=sorted(unknowns))


__all__ = [
    "PythonDbMappingDocument",
    "PythonDbMappingRequest",
    "PythonDbMappingResult",
    "SUPPORTS",
    "extract_python_mappings",
]


SUPPORTS = CapabilityDescriptor(
    kinds=(
        "engine-url",
        "manager-query",
        "migration-table",
        "model-column",
        "model-table",
        "raw-sql",
        "settings-database",
    ),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
