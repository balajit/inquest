"""Outbox tables. One per Base so each chain carries its own deliveries."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase, MetadataBase


class OutboxMixin:
    """Shared columns. Concrete rows bind to exactly one Base below."""

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False)
    outbox_key: Mapped[str] = mapped_column(String(128), nullable=False)
    topic: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("tenant_id", "outbox_key", name="uq_outbox_tenant_outbox"),)


class MetadataOutbox(OutboxMixin, MetadataBase):
    """Metadata-chain deliveries."""

    __tablename__ = "outbox"


class InvestigationsOutbox(OutboxMixin, InvestigationsBase):
    """Investigations-chain deliveries."""

    __tablename__ = "outbox"
