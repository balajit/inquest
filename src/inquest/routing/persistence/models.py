"""Routing investigations table. One row per engine per turn."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase


class RoutingDecisionRow(InvestigationsBase):
    """One recorded routing answer. Natural key adds strategy so agentic and
    deterministic hints sit side by side for the same turn."""

    __tablename__ = "routing_decision"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "investigation_id",
            "turn_index",
            "strategy",
            name="uq_routing_tenant_investigation_turn_strategy",
        ),
        Index("ix_routing_tenant_investigation", "tenant_id", "investigation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    investigation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    turn_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    frame_id: Mapped[str] = mapped_column(String(128), nullable=False)
    strategy: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, default="no_match")
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    inventory_digest: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    hints: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = ["RoutingDecisionRow"]
