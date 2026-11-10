"""Registry persistence rows. Tenant-owned onboarding captures."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import InvestigationsBase


class RepositoryRegistryRow(InvestigationsBase):
    """Stored repository capture. Natural key is (tenant_id, repo_root)."""

    __tablename__ = "repository_registry"
    __table_args__ = (
        UniqueConstraint("tenant_id", "repo_root", name="uq_registry_tenant_root"),
        Index("ix_registry_tenant_root", "tenant_id", "repo_root"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    repo_root: Mapped[str] = mapped_column(String(512), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    """Null only on pre-kind rows, which derive via the grandfather rule."""
    services: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    provides: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    external_services: Mapped[list[dict[str, object]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    datasources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    datasource_schemas: Mapped[dict[str, list[str]]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    ignored_findings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    owns: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    exposed_paths: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    responsibilities: Mapped[str] = mapped_column(Text, nullable=False, default="")
    workflows: Mapped[str] = mapped_column(Text, nullable=False, default="")
    inventory_digest: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    registry_digest: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    source_revision: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = ["RepositoryRegistryRow"]
