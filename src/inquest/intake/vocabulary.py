"""Tenant vocabulary. Grounded table names plus frozen checkout terms.

The extractor consults this view to promote shape-only tokens to grounded
kinds. Assembly reads stored state only: the profile's frozen term block plus
one stored catalog snapshot per subject datasource. Absent snapshots mean
absent terms, never errors; actual row retrieval still passes grant checks
downstream, where it always has.
"""

from __future__ import annotations

import re
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.model import TenantProfile, VocabularyTerm
from inquest.runtime.db import CatalogSnapshotPort, StoredCatalog

logger = get_logger(__name__)

_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|_|-")
BIND_FLOOR = 0.55


class TableVocabulary(BaseModel):
    """Grounded table names plus columns for one subject datasource."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    table: str = Field(min_length=1, description="Table name as stored in the snapshot.")
    columns: tuple[str, ...] = Field(default=(), description="Column names as stored.")


class VocabularySnapshot(BaseModel):
    """Everything the extractor may consult. Assembled per accept, never stored."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    profile_name: str = Field(min_length=1, description="Profile the vocabulary froze under.")
    profile_revision: str = Field(min_length=1, description="Profile pin at assembly time.")
    terms: tuple[VocabularyTerm, ...] = Field(default=(), description="Frozen checkout terms.")
    tables: tuple[TableVocabulary, ...] = Field(
        default=(), description="Grounded tables, sorted by datasource then table."
    )
    datasources: tuple[str, ...] = Field(default=(), description="Subject datasource ids.")
    snapshot_fingerprints: tuple[str, ...] = Field(
        default=(), description="Catalog fingerprints consumed, sorted for the log line."
    )


@runtime_checkable
class VocabularyPort(Protocol):
    """Tenant vocabulary seam. Reads stored state only, never live systems."""

    def snapshot(self, tenant_id: str, profile: TenantProfile) -> VocabularySnapshot:
        """Assemble one vocabulary view from the profile block plus stored snapshots."""
        ...


def normalize_identifier(raw: str) -> str:
    """Canonical fold: split camel and snake joints, lowercase, rejoin."""
    return "_".join(part.lower() for part in _SPLIT_RE.split(raw.strip()) if part)


def alias_score(term: VocabularyTerm, mention: str) -> float:
    """Exact alias 1.0, normalized match 0.8, anything else 0.0."""
    cleaned = mention.strip().strip("\"'`")
    if not cleaned:
        return 0.0
    if cleaned == term.name or cleaned in term.aliases:
        return 1.0
    wanted = normalize_identifier(cleaned)
    for alias in (term.name, *term.aliases):
        if normalize_identifier(alias) == wanted:
            return 0.8
    return 0.0


def bind_term_name(terms: tuple[VocabularyTerm, ...], mention: str) -> str | None:
    """Best canonical name at or above the floor. Below floor returns None."""
    best: VocabularyTerm | None = None
    best_score = 0.0
    for term in terms:
        score = alias_score(term, mention)
        if score > best_score:
            best, best_score = term, score
    if best is None or best_score < BIND_FLOOR:
        return None
    return best.name


def build_snapshot(profile: TenantProfile, snapshots: list[StoredCatalog]) -> VocabularySnapshot:
    """Assemble a deterministic snapshot. Union of subject snapshots, sorted."""
    tables = sorted(
        (
            TableVocabulary(
                datasource_id=snapshot.datasource_id,
                table=table.table_ref.table_name,
                columns=tuple(column.name for column in table.columns),
            )
            for snapshot in snapshots
            for table in snapshot.tables
        ),
        key=lambda entry: (entry.datasource_id, entry.table),
    )
    return VocabularySnapshot(
        tenant_id=profile.tenant_id,
        profile_name=profile.name,
        profile_revision=profile.revision,
        terms=profile.vocabulary,
        tables=tuple(tables),
        datasources=tuple(sorted({subject.datasource_id for subject in profile.subjects})),
        snapshot_fingerprints=tuple(sorted({snapshot.fingerprint for snapshot in snapshots})),
    )


class VocabularyService:
    """VocabularyPort over stored snapshots. Absent snapshots mean absent terms."""

    def __init__(self, snapshots: CatalogSnapshotPort) -> None:
        self._snapshots = snapshots

    @traced("intake.vocabulary.snapshot")
    @timed("intake.vocabulary.snapshot")
    def snapshot(self, tenant_id: str, profile: TenantProfile) -> VocabularySnapshot:
        """Read one stored snapshot per subject datasource. Misses stay missing."""
        logger.debug(
            "vocabulary snapshot requested tenant_id=%s profile=%s subjects=%d terms=%d",
            tenant_id,
            profile.name,
            len(profile.subjects),
            len(profile.vocabulary),
        )
        stored = [
            self._snapshots.get(tenant_id, subject.datasource_id) for subject in profile.subjects
        ]
        present = [snapshot for snapshot in stored if snapshot is not None]
        view = build_snapshot(profile, present)
        logger.info(
            "vocabulary snapshot assembled tenant_id=%s profile=%s revision=%s "
            "tables=%d terms=%d fingerprints=%s",
            tenant_id,
            profile.name,
            profile.revision,
            len(view.tables),
            len(view.terms),
            bounded(view.snapshot_fingerprints),
        )
        return view


__all__ = [
    "BIND_FLOOR",
    "TableVocabulary",
    "VocabularyPort",
    "VocabularyService",
    "VocabularySnapshot",
    "VocabularyTerm",
    "alias_score",
    "bind_term_name",
    "build_snapshot",
    "normalize_identifier",
]
