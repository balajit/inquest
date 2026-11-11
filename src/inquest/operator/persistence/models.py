"""Operator metadata tables. Identity, membership, records, applications, credentials.

Every tenant row carries tenant_id with row-level isolation enforced in the
migration policy and asserted in every repository predicate. The operator row
is the single documented exception: it scopes no tenant.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from inquest.foundation.persistence.core.base import MetadataBase


class OperatorRow(MetadataBase):
    """The representative entity. One row per deployment; never tenant-scoped."""

    __tablename__ = "operator"
    __table_args__ = (
        UniqueConstraint("external_subject", "external_issuer", name="uq_operator_external"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    contact: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    tenant_prefix: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    password_salt: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    failed_attempts: Mapped[int] = mapped_column(nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    local_disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sso_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sso_issuer: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    sso_client_id: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    sso_tenant_hint: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    external_subject: Mapped[str | None] = mapped_column(String(256), nullable=True)
    external_issuer: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TenantRow(MetadataBase):
    """One group under the operator. Natural key is tenant_id, immutable."""

    __tablename__ = "tenant"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_tenant_tenant_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    operator_id: Mapped[str] = mapped_column(String(128), nullable=False, default="", index=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    contact: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class InquestUserRow(MetadataBase):
    """One human identity. Standing derives from memberships, never stored."""

    __tablename__ = "inquest_user"
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    operator_id: Mapped[str] = mapped_column(String(128), nullable=False, default="", index=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    contact: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    external_subject: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    external_issuer: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    password_salt: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    failed_attempts: Mapped[int] = mapped_column(nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    local_disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class MembershipRow(MetadataBase):
    """One user's standing in one tenant. Revocation marks, never deletes."""

    __tablename__ = "tenant_membership"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_membership_tenant_user"),
        Index("ix_membership_tenant", "tenant_id"),
        Index("ix_membership_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    granted_by: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class OperatorRecordRow(MetadataBase):
    """One onboarding lifecycle record. State moves forward only."""

    __tablename__ = "operator_record"
    __table_args__ = (Index("ix_record_tenant_kind", "tenant_id", "kind"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="requested")
    requester: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    validation_report: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    probe_evidence: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    approved_revision: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    reviewer: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    decision: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ApplicationProfileRow(MetadataBase):
    """One onboarded application. Natural key is tenant plus name, immutable."""

    __tablename__ = "application_profile"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_application_tenant_name"),
        Index("ix_application_tenant", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    repos: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    services: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    systems: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
    owner_team: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    contact: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    credential: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    orgs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    revision: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class OperatorKeyRow(MetadataBase):
    """One envelope key per operator. Wraps SSO secret ciphertext, never leaves storage."""

    __tablename__ = "operator_key"
    __table_args__ = (UniqueConstraint("operator_id", name="uq_operator_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    operator_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    key_material: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OperatorSecretRow(MetadataBase):
    """One operator-scoped secret. Ciphertext only; plaintext never persisted."""

    __tablename__ = "operator_secret"
    __table_args__ = (
        UniqueConstraint("operator_id", "name", name="uq_operator_secret_name"),
        Index("ix_operator_secret_operator", "operator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    operator_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class TenantKeyRow(MetadataBase):
    """One envelope key per tenant. Wraps credential ciphertext, never leaves storage."""

    __tablename__ = "tenant_key"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_key_tenant"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    key_material: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TenantDatasourceRow(MetadataBase):
    """One shared datasource definition. Names only; secrets stay in credentials."""

    __tablename__ = "tenant_datasource"
    __table_args__ = (
        UniqueConstraint("tenant_id", "datasource_id", name="uq_datasource_tenant_name"),
        Index("ix_datasource_tenant", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    datasource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    dialect: Mapped[str] = mapped_column(String(16), nullable=False, default="postgresql")
    credential: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    host: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    port: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    database: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    tcps: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    schemas: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    tables: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    stats_polling_disabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class TenantCredentialRow(MetadataBase):
    """One encrypted credential. Ciphertext only; plaintext never persisted."""

    __tablename__ = "tenant_credential"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_credential_tenant_name"),
        Index("ix_credential_tenant", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    scopes_observed: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ProfileChangeRow(MetadataBase):
    """Append-only change record. Inserts only; updates never happen."""

    __tablename__ = "profile_change"
    __table_args__ = (Index("ix_change_tenant_profile", "tenant_id", "profile_name"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    profile_name: Mapped[str] = mapped_column(String(128), nullable=False)
    field: Mapped[str] = mapped_column(String(64), nullable=False)
    old_digest: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    new_digest: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    operator_record_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    actor: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DatasourceSweepRunRow(MetadataBase):
    """One datasource sweep run. Durable handle for resume across restarts.

    Re-run resumes from what was already started: the latest row per
    (tenant, datasource) is the single-flight key, and a restart marks
    running rows interrupted so the next trigger starts fresh. No RLS;
    tenant isolation rides the tenant_id predicate like candidates.
    """

    __tablename__ = "datasource_sweep_run"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_sweep_run_id"),
        Index("ix_sweep_run_tenant_datasource", "tenant_id", "datasource_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    datasource_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    configuration_key: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    owners_done: Mapped[int] = mapped_column(nullable=False, default=0)
    owners_total: Mapped[int] = mapped_column(nullable=False, default=0)
    tables_swept: Mapped[int] = mapped_column(nullable=False, default=0)
    tables_refused: Mapped[int] = mapped_column(nullable=False, default=0)
    failed_tables: Mapped[int] = mapped_column(nullable=False, default=0)
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class RepoCloneRunRow(MetadataBase):
    """One repo clone run. Durable handle for resume across restarts.

    Re-run resumes from what was already started: the latest row per
    (tenant, repo_root, branch) names the checkout being built, and a
    restart marks cloning rows queued so the next capture retries. No RLS;
    tenant isolation rides the tenant_id predicate like candidates.
    """

    __tablename__ = "repo_clone_run"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_clone_run_id"),
        Index("ix_clone_run_tenant_repo", "tenant_id", "repo_root"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    repo_root: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    branch: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    remote_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    revision_sha: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    attempt: Mapped[int] = mapped_column(nullable=False, default=1)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ProfileRepoCandidateRow(MetadataBase):
    """One enumerated org repo under a profile. Selection and stage persist.

    Enumeration snapshots, never evidence: unseen repos enter as known,
    the admin's selected flag is only ever set by the admin, and the
    worker only advances stage. The registry keeps captured evidence;
    deleting the profile cascades these rows and leaves evidence alone.
    """

    __tablename__ = "profile_repo_candidate"
    __table_args__ = (
        UniqueConstraint("profile_id", "repo_root", name="uq_candidate_profile_repo"),
        Index("ix_candidate_tenant", "tenant_id"),
        Index("ix_candidate_profile", "profile_id"),
        Index("ix_candidate_org", "org"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    repo_root: Mapped[str] = mapped_column(String(320), nullable=False)
    display_root: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    org: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    remote_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False, default="known")
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    enumerated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


__all__ = [
    "ApplicationProfileRow",
    "DatasourceSweepRunRow",
    "InquestUserRow",
    "MembershipRow",
    "OperatorRecordRow",
    "OperatorRow",
    "ProfileChangeRow",
    "ProfileRepoCandidateRow",
    "RepoCloneRunRow",
    "TenantDatasourceRow",
    "TenantCredentialRow",
    "TenantKeyRow",
    "TenantRow",
]
