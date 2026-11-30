"""C02 investigations tables. Turns, memory entries, and claim drafts."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase


class ReasoningTurnRow(InvestigationsBase):
    """One executed turn. Natural key plus derived turn key."""

    __tablename__ = "reasoning_turn"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "investigation_id", "turn_index", name="uq_turn_tenant_investigation_turn"
        ),
        UniqueConstraint("tenant_id", "turn_key", name="uq_turn_tenant_turn"),
        Index("ix_turn_tenant_investigation", "tenant_id", "investigation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    turn_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    frame_id: Mapped[str] = mapped_column(String(128), nullable=False)
    frame_version: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tokens_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    turn_key: Mapped[str] = mapped_column(String(64), nullable=False)
    classification: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ReasoningMemoryRow(InvestigationsBase):
    """One planner or working memory entry. Upsert by key."""

    __tablename__ = "reasoning_memory"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "investigation_id", "key", name="uq_memory_tenant_investigation_key"
        ),
        Index("ix_memory_tenant_investigation", "tenant_id", "investigation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ReasoningClaimRow(InvestigationsBase):
    """One drafted claim. At most one per turn; C03 will ascertain by id."""

    __tablename__ = "reasoning_claim"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "investigation_id", "turn_index", name="uq_claim_tenant_investigation_turn"
        ),
        Index("ix_claim_tenant_investigation", "tenant_id", "investigation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    turn_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    orientation_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    provability: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = ["ReasoningClaimRow", "ReasoningMemoryRow", "ReasoningTurnRow"]
