"""Checkout analysis for the capture chain. Mined values, never asserted.

One sync entry point over a finished clone: service names, datasource
scopes, and owned tables, mirroring the scan route's proposal semantics.
Every part fails soft to empty so analysis never fails a capture; the row
stays provisional until a human adopts. Empty is a legal result — no slug
or canonical fallbacks are ever recorded.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.capabilities import scan_repo_capabilities
from inquest.code_intel.db_mapping import DbMappingFinding, build_proposal
from inquest.code_intel.java.db_mapping import (
    JavaDbMappingDocument,
    JavaDbMappingRequest,
    extract_java_mappings,
)
from inquest.code_intel.model import RevisionScope, TableSchema
from inquest.code_intel.parse import OversizedSource, parse_source
from inquest.code_intel.python.db_mapping import (
    PythonDbMappingDocument,
    PythonDbMappingRequest,
    extract_python_mappings,
)
from inquest.code_intel.service_names import extract_provides, extract_service_names
from inquest.code_intel.tables import DdlLimitation, parse_ddl
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)

_MAX_XML_FILES = 32
"""Mapper and descriptor reads per checkout. Counted, never all of them."""

_MAX_XML_BYTES = 65536
"""Per-XML-file read cap. Larger files are skipped, never truncated mid-parse."""


class FactsDocument(Protocol):
    """Corpus document surface the analyzer needs. Path plus text."""

    @property
    def path(self) -> str: ...
    @property
    def text(self) -> str: ...


class TextDocument(Protocol):
    @property
    def text(self) -> str: ...

    @property
    def path(self) -> str: ...


class FileAnalysis(BaseModel):
    """Outcome for one discovered source or mapping file."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1)
    language: str = Field(min_length=1)
    status: str = Field(min_length=1)
    symbols: int = Field(default=0, ge=0)
    error: str = ""


class RepositoryAnalysis(BaseModel):
    """Complete/partial/failed repository analysis with bounded evidence."""

    model_config = ConfigDict(frozen=True)

    scope: RevisionScope
    status: str = Field(description="COMPLETE, PARTIAL, or FAILED.")
    discovered_files: int = Field(ge=0)
    analyzed_files: int = Field(ge=0)
    skipped_files: int = Field(ge=0)
    failed_files: int = Field(ge=0)
    files: tuple[FileAnalysis, ...] = ()
    mapping_findings: tuple[DbMappingFinding, ...] = ()
    unknown_tables: tuple[str, ...] = ()
    ddl_tables: tuple[TableSchema, ...] = ()
    ddl_limitations: tuple[DdlLimitation, ...] = ()
    limitations: tuple[str, ...] = ()
    stage_failures: tuple[str, ...] = ()


def analyze_repository(
    scope: RevisionScope,
    facts_docs: Sequence[FactsDocument],
    ddl_docs: Sequence[TextDocument] = (),
    mapping_docs: Sequence[TextDocument] = (),
    xml_skips: Sequence[str] = (),
) -> RepositoryAnalysis:
    """Analyze a bounded repository snapshot without hiding file-level gaps."""
    files: list[FileAnalysis] = []
    symbols = 0
    failures: list[str] = []
    for document in facts_docs:
        try:
            language = "java" if document.path.lower().endswith(".java") else "python"
            outcome = parse_source(scope, document.path, document.text)
            symbols += len(outcome.symbols)
            files.append(
                FileAnalysis(
                    path=document.path,
                    language=language,
                    status="ANALYZED",
                    symbols=len(outcome.symbols),
                )
            )
        except OversizedSource as exc:
            files.append(
                FileAnalysis(
                    path=document.path, language="source", status="SKIPPED", error=str(exc)
                )
            )
        except Exception as exc:  # noqa: BLE001 - repository report retains stage failure
            detail = f"{document.path}: {type(exc).__name__}: {str(exc)[:200]}"
            failures.append(detail)
            files.append(
                FileAnalysis(path=document.path, language="source", status="FAILED", error=detail)
            )
    ddl_texts = [document.text for document in ddl_docs]
    ddl_tables = tuple(table for text in ddl_texts for table in parse_ddl(text, scope.repo_ref))
    java_result = extract_java_mappings(
        JavaDbMappingRequest(
            documents=[JavaDbMappingDocument(path=doc.path, text=doc.text) for doc in mapping_docs]
        )
    )
    python_result = extract_python_mappings(
        PythonDbMappingRequest(
            documents=[
                PythonDbMappingDocument(path=doc.path, text=doc.text) for doc in mapping_docs
            ]
        )
    )
    all_findings = tuple([*java_result.findings, *python_result.findings])
    unknown = tuple(sorted(set(java_result.unknown_tables) | set(python_result.unknown_tables)))
    limitations = tuple([*xml_skips])
    status = "FAILED" if failures else ("PARTIAL" if limitations or unknown else "COMPLETE")
    return RepositoryAnalysis(
        scope=scope,
        status=status,
        discovered_files=len(facts_docs) + len(ddl_docs) + len(mapping_docs),
        analyzed_files=sum(file.status == "ANALYZED" for file in files),
        skipped_files=sum(file.status == "SKIPPED" for file in files),
        failed_files=len(failures),
        files=tuple(files),
        mapping_findings=all_findings,
        unknown_tables=unknown,
        ddl_tables=ddl_tables,
        limitations=limitations,
        stage_failures=tuple(failures),
    )


@dataclass(frozen=True)
class CheckoutAnalysis:
    """Mined capture content. Empty is legal, gaps explicit."""

    services: tuple[str, ...] = ()
    datasources: tuple[str, ...] = ()
    provides: tuple[str, ...] = ()
    owns: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    truncated: bool = False
    unknown_tables: tuple[str, ...] = field(default=())
    datasource_claims: dict[str, list[str]] = field(default_factory=dict)
    mapping_skips: tuple[str, ...] = ()


def collect_xml_documents(dest: Path) -> list[JavaDbMappingDocument]:
    """Bounded Spring mapper and descriptor reads. Skips oversized files."""
    return collect_xml_documents_report(dest)[0]


def collect_xml_documents_report(dest: Path) -> tuple[list[JavaDbMappingDocument], tuple[str, ...]]:
    """Read XML documents and retain paths skipped by the bounded collector."""
    documents: list[JavaDbMappingDocument] = []
    skipped: list[str] = []
    try:
        candidates = sorted(dest.rglob("*.xml"))
    except OSError:
        return documents, (str(dest),)
    for path in candidates[_MAX_XML_FILES:]:
        skipped.append(f"{path}:xml file limit")
    for path in candidates[:_MAX_XML_FILES]:
        try:
            if path.stat().st_size > _MAX_XML_BYTES or not path.is_file():
                skipped.append(f"{path}:xml size or file check")
                continue
            documents.append(JavaDbMappingDocument(path=str(path), text=path.read_text("utf-8")))
        except (OSError, ValueError):
            skipped.append(f"{path}:xml read failed")
            continue
    return documents, tuple(skipped)


def analyze_checkout(
    dest: Path,
    canonical: str,
    facts_docs: Sequence[FactsDocument],
    xml_docs: Sequence[JavaDbMappingDocument],
    known_datasources: Mapping[str, Sequence[str]] | None = None,
    mapping_skips: Sequence[str] = (),
) -> CheckoutAnalysis:
    """Mine services, datasources, owns, and datasource claims from one checkout.

    JNDI/config datasource names match known ids (case-insensitive); a
    matched id claims the owned tables intersected with its approved scope
    (all owned tables when the scope is empty). Unmatched names claim no
    schemas — the id alone forces the author's decision downstream.
    Analysis never raises: doubles and odd trees mine nothing, and empty
    stays empty — no slug or canonical fallbacks.
    """
    try:
        capabilities = scan_repo_capabilities(dest)
        kinds = tuple(capabilities.datasource_kinds)
        languages = tuple(capabilities.languages)
        truncated = bool(capabilities.truncated)
    except Exception:
        kinds, languages, truncated = (), (), False
        logger.debug("capability scan failed repo_root=%s", canonical, exc_info=True)
    try:
        names = tuple(proposal.name for proposal in extract_service_names(dest) if proposal.name)
    except Exception:
        names = ()
        logger.debug("service mining failed repo_root=%s", canonical, exc_info=True)
    try:
        coordinates = tuple(
            proposal.coordinate for proposal in extract_provides(dest) if proposal.coordinate
        )
    except Exception:
        coordinates = ()
        logger.debug("provides mining failed repo_root=%s", canonical, exc_info=True)
    try:
        java_result = extract_java_mappings(
            JavaDbMappingRequest(
                documents=[
                    JavaDbMappingDocument(path=doc.path, text=doc.text)
                    for doc in facts_docs
                    if doc.path.endswith(".java")
                ]
                + list(xml_docs)
            )
        )
        python_result = extract_python_mappings(
            PythonDbMappingRequest(
                documents=[
                    PythonDbMappingDocument(path=doc.path, text=doc.text)
                    for doc in facts_docs
                    if doc.path.endswith(".py")
                ]
            )
        )
        proposal = build_proposal(
            canonical,
            [*java_result.findings, *python_result.findings],
            datasource_kinds=kinds,
            unknown_tables=[*java_result.unknown_tables, *python_result.unknown_tables],
        )
        owns = tuple(proposal.owned_tables)
        unknown = tuple(proposal.unknown_tables)
        jndi_names = tuple(capabilities.jndi_datasources)
    except Exception:
        owns, unknown, jndi_names = (), (), ()
        logger.debug("mapping analysis failed repo_root=%s", canonical, exc_info=True)
    known = {str(key).lower(): str(key) for key in (known_datasources or {})}
    claims: dict[str, list[str]] = {}
    for raw_name in jndi_names:
        lowered = raw_name.strip().lower()
        if not lowered:
            continue
        if lowered in known:
            canonical_id = known[lowered]
            scope = set(known_datasources[canonical_id]) if known_datasources else set()
            claimed = sorted(set(owns) & scope) if scope else sorted(set(owns))
            claims[canonical_id] = claimed
        else:
            claims.setdefault(raw_name.strip(), [])
    return CheckoutAnalysis(
        services=names,
        datasources=kinds,
        provides=coordinates,
        owns=owns,
        languages=languages,
        truncated=truncated,
        unknown_tables=unknown,
        datasource_claims=claims,
        mapping_skips=tuple(mapping_skips),
    )


__all__ = [
    "CheckoutAnalysis",
    "FileAnalysis",
    "RepositoryAnalysis",
    "analyze_repository",
    "analyze_checkout",
    "collect_xml_documents",
    "collect_xml_documents_report",
]
