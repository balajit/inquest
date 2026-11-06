"""Observation persistence rows. Discovered custom types, pinned per corpus."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase


class TransientTypeObservationRow(InvestigationsBase):
    """Stored discovery observation. Natural key adds the corpus digest."""

    __tablename__ = "transient_type_observation"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "repo_root",
            "corpus_digest",
            "type_name",
            name="uq_transient_tenant_root_digest_type",
        ),
        Index("ix_transient_tenant_root_digest", "tenant_id", "repo_root", "corpus_digest"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    repo_root: Mapped[str] = mapped_column(String(512), nullable=False)
    corpus_digest: Mapped[str] = mapped_column(String(128), nullable=False)
    type_name: Mapped[str] = mapped_column(String(1024), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    delegate_target: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    discovered_pass: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


__all__ = ["TransientTypeObservationRow"]
