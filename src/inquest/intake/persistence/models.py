"""C08 investigations tables. Frames plus triaged jobs."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase


class IntakeFrameRow(InvestigationsBase):
    """One frozen frame. Unique per tenant by frame id."""

    __tablename__ = "intake_frame"
    __table_args__ = (
        UniqueConstraint("tenant_id", "frame_id", name="uq_frame_tenant_frame"),
        Index("ix_frame_tenant", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    frame_id: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(16), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    references: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    problem_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class IntakeJobRow(InvestigationsBase):
    """One triaged job. Replay by derived submission key, duplicate by frame."""

    __tablename__ = "intake_job"
    __table_args__ = (
        UniqueConstraint("tenant_id", "investigation_id", name="uq_job_tenant_investigation"),
        UniqueConstraint("tenant_id", "submission_key", name="uq_job_tenant_submission"),
        Index("ix_job_tenant_investigation", "tenant_id", "investigation_id"),
        Index("ix_job_tenant_frame", "tenant_id", "frame_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    frame_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    disposition: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duplicate_of_job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    submission_key: Mapped[str] = mapped_column(String(64), nullable=False)
    dispatch_intent: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = ["IntakeFrameRow", "IntakeJobRow"]
