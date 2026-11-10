"""Operator service bundle. Db stores in prod, fakes in tests, never globals."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from aiolimiter import AsyncLimiter
from fastapi import HTTPException, Request

from inquest.operator.applications import ApplicationProfile, RepoCandidate
from inquest.operator.auth import LocalCredential
from inquest.operator.credentials import CredentialStorePort
from inquest.operator.datasources import TenantDatasource
from inquest.operator.model import Membership, Operator, OperatorUser, Tenant
from inquest.operator.run_records import CloneRunRecord, SweepRunRecord
from inquest.operator.sso import JwksCache
from inquest.registry.model import RepositoryDetails


@runtime_checkable
class OperatorStorePort(Protocol):
    """The representative entity row. Upsert by id, never tenant-scoped."""

    async def put(self, operator: Operator) -> Operator:
        """Upsert the operator row by id."""
        ...

    async def get(self, operator_id: str) -> Operator | None:
        """Return the operator row, or None when absent."""
        ...

    async def list(self) -> list[Operator]:
        """Every operator by id. Estates are small; the landing page needs the set."""
        ...

    async def find_by_external(self, subject: str, issuer: str) -> Operator | None:
        """Operator bound to one IdP subject, or None. Powers SSO root signin."""
        ...

    async def count(self) -> int:
        """Operator row count. Zero means the estate is not bootstrapped."""
        ...

    async def sole(self) -> Operator | None:
        """The operator when exactly one exists. None otherwise."""
        ...

    async def get_local_credential(self, operator_id: str) -> LocalCredential | None:
        """Root credential state. Hash never leaves the store layer."""
        ...

    async def set_local_credential(self, operator_id: str, salt_hex: str, hash_hex: str) -> bool:
        """Set the root password. False when unknown."""
        ...

    async def update_attempts(
        self, operator_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        """Record one attempt outcome. False when unknown."""
        ...

    async def clear_local_credential(self, operator_id: str) -> bool:
        """Remove the root password. False when unknown or already absent."""
        ...

    async def set_local_disabled(self, operator_id: str, disabled: bool) -> bool:
        """Cut the root over to SSO-only or back. False when unknown."""
        ...


@runtime_checkable
class TenantStorePort(Protocol):
    """Tenant rows. Creation is idempotent by natural key."""

    async def get(self, tenant_id: str) -> Tenant | None:
        """Return one tenant, or None when never created."""
        ...

    async def create(self, tenant: Tenant) -> Tenant:
        """Create the tenant row. Replays return the recorded row."""
        ...

    async def list_for_operator(self, operator_id: str) -> list[Tenant]:
        """All tenants of one operator. Operator predicate always on."""
        ...

    async def set_profile(
        self, tenant_id: str, display_name: str | None, contact: str | None
    ) -> Tenant | None:
        """Update display name and contact. None when unknown; id never changes."""
        ...


@runtime_checkable
class UserStorePort(Protocol):
    """User identity rows. Upsert by natural key, never a conflict."""

    async def ensure(self, user: OperatorUser) -> OperatorUser:
        """Upsert by natural key. Identity rows never conflict."""
        ...

    async def get(self, user_id: str) -> OperatorUser | None:
        """Return one user, or None when never seen."""
        ...

    async def get_by_external(self, subject: str, issuer: str) -> OperatorUser | None:
        """Resolve one user by IdP attestation. None when never linked."""
        ...

    async def set_external(self, user_id: str, subject: str, issuer: str) -> OperatorUser | None:
        """Bind an IdP attestation. None when the user is unknown."""
        ...

    async def clear_external(self, user_id: str) -> bool:
        """Unlink one user's IdP attestation. False when unknown or already unlinked."""
        ...

    async def list_for_operator(self, operator_id: str) -> list[OperatorUser]:
        """All users of one operator. Operator predicate always on."""
        ...

    async def get_local_credential(self, user_id: str) -> LocalCredential | None:
        """Local-door state. Hash never leaves the store layer."""
        ...

    async def set_local_credential(self, user_id: str, salt_hex: str, hash_hex: str) -> bool:
        """Set a user's password. False when unknown."""
        ...

    async def clear_local_credential(self, user_id: str) -> bool:
        """Remove a user's password. False when unknown or absent."""
        ...

    async def update_attempts(
        self, user_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        """Record one attempt outcome. False when unknown."""
        ...

    async def set_local_disabled(self, user_id: str, disabled: bool) -> bool:
        """Cut a user over to SSO-only or back. False when unknown."""
        ...

    async def set_profile(
        self, user_id: str, display_name: str | None, contact: str | None
    ) -> OperatorUser | None:
        """Update display name and contact. None when unknown; id never changes."""
        ...


@runtime_checkable
class ApplicationStorePort(Protocol):
    """Application profiles keyed by (tenant_id, name). Upsert by natural key."""

    async def put(self, profile: ApplicationProfile) -> ApplicationProfile:
        """Upsert by natural key. Names never change; content does."""
        ...

    async def get(self, tenant_id: str, name: str) -> ApplicationProfile | None:
        """Return one application, or None when never onboarded."""
        ...

    async def list_for_tenant(self, tenant_id: str) -> list[ApplicationProfile]:
        """All applications for one tenant. Tenant predicate always on."""
        ...

    async def delete(self, tenant_id: str, name: str) -> bool:
        """Remove one application. False when nothing stored; idempotent."""
        ...


@runtime_checkable
class RepositoryCandidateStorePort(Protocol):
    """Enumerated org repos under a profile. Snapshot plus decision state."""

    async def upsert_known(
        self,
        tenant_id: str,
        profile_name: str,
        org: str,
        entries: tuple[tuple[str, str, str], ...],
    ) -> dict[str, int]:
        """Snapshot one org enumeration. Entries are (root, display, remote_id)."""
        ...

    async def list_for_profile(self, tenant_id: str, profile_name: str) -> list[RepoCandidate]:
        """All candidates for one profile, ordered by org then repo."""
        ...

    async def set_selected(
        self,
        tenant_id: str,
        profile_name: str,
        roots: tuple[str, ...] | None,
        org: str | None,
        value: bool,
    ) -> int:
        """Flip the admin's selected flag. Returns the changed count."""
        ...

    async def claim_for_run(
        self, tenant_id: str, profile_name: str, roots: tuple[str, ...] | None
    ) -> list[RepoCandidate]:
        """Move selected rows to queued for one processing run."""
        ...

    async def advance_stage(
        self,
        tenant_id: str,
        profile_name: str,
        repo_root: str,
        stage: str,
        outcome: str = "",
        detail: str = "",
    ) -> bool:
        """Move one row forward in its lifecycle. False when absent."""
        ...

    async def delete_for_profile(self, tenant_id: str, profile_name: str) -> int:
        """Remove every candidate of one profile. Selection dies with it."""
        ...

    async def delete_for_org(self, tenant_id: str, profile_name: str, org: str) -> int:
        """Drop one disclaimed org's snapshots."""
        ...


@runtime_checkable
class DatasourceCatalogStorePort(Protocol):
    """Tenant datasource definitions. Names only; secrets stay in credentials."""

    async def put(self, entry: TenantDatasource) -> TenantDatasource:
        """Upsert one definition by natural key. Scope edits unverify."""
        ...

    async def get(self, tenant_id: str, datasource_id: str) -> TenantDatasource | None:
        """Return one definition, or None when never defined."""
        ...

    async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]:
        """All definitions for one tenant, in datasource_id order."""
        ...

    async def delete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one definition. False when absent; idempotent."""
        ...

    async def set_verified(
        self, tenant_id: str, datasource_id: str, verified: bool
    ) -> TenantDatasource | None:
        """Flip verified after a probe. None when never defined."""
        ...


@runtime_checkable
class RepositoryRegistryStorePort(Protocol):
    """Captured repo rows. Reads only; capture lives elsewhere."""

    async def get(self, tenant_id: str, repo_root: str) -> RepositoryDetails | None:
        """One captured repo, or None when never captured."""
        ...

    async def list_for_tenant(self, tenant_id: str) -> list[RepositoryDetails]:
        """All captured repos for one tenant. Tenant predicate always on."""
        ...

    async def record(self, entry: RepositoryDetails) -> RepositoryDetails:
        """Upsert one capture; replay returns recorded. Commits before returning."""
        ...


@runtime_checkable
class MembershipStorePort(Protocol):
    """Membership grants. Recorded acts with reason required."""

    async def grant(self, membership: Membership) -> Membership:
        """Record one grant. New defaults move the user's older default."""
        ...

    async def revoke(self, tenant_id: str, user_id: str) -> bool:
        """Stamp revocation. False when no live row existed."""
        ...

    async def list_for_user(self, user_id: str) -> list[Membership]:
        """All rows for one user, tenant-major. Revoked included for audit."""
        ...

    async def list_for_tenant(self, tenant_id: str) -> list[Membership]:
        """All rows for one tenant. Tenant predicate always on."""
        ...


@runtime_checkable
class SweepRunStorePort(Protocol):
    """Durable sweep handles. Tenant predicate always on; no new RLS."""

    async def put(self, record: SweepRunRecord) -> SweepRunRecord:
        """Upsert one sweep run by run_id."""
        ...

    async def get(self, run_id: str) -> SweepRunRecord | None:
        """Return one run by id, or None when never started."""
        ...

    async def latest_for_datasource(
        self, tenant_id: str, datasource_id: str
    ) -> SweepRunRecord | None:
        """Latest run for one datasource, or None when never swept."""
        ...

    async def find_by_idempotency(
        self, tenant_id: str, datasource_id: str, idempotency_key: str
    ) -> SweepRunRecord | None:
        """Replay key lookup. Empty keys never match."""
        ...

    async def mark_interrupted(self, tenant_id: str) -> int:
        """Fail running rows after a restart. Returns the marked count."""
        ...


@runtime_checkable
class CloneRunStorePort(Protocol):
    """Durable clone handles. Tenant predicate always on; no new RLS."""

    async def put(self, record: CloneRunRecord) -> CloneRunRecord:
        """Upsert one clone run by run_id."""
        ...

    async def get(self, run_id: str) -> CloneRunRecord | None:
        """Return one run by id, or None when never started."""
        ...

    async def latest_for_repo(
        self, tenant_id: str, repo_root: str, branch: str = ""
    ) -> CloneRunRecord | None:
        """Latest run for one repo, or None when never captured."""
        ...

    async def requeue_cloning(self, tenant_id: str) -> int:
        """Move cloning rows back to queued after a restart. Returns count."""
        ...


@dataclass(frozen=True)
class OperatorServices:
    """One operator bundle. Built once per app variant, like EdgeServices."""

    operators: OperatorStorePort
    tenants: TenantStorePort
    users: UserStorePort
    memberships: MembershipStorePort
    operator_secrets: OperatorSecretStorePort
    applications: ApplicationStorePort
    candidates: RepositoryCandidateStorePort
    datasources: DatasourceCatalogStorePort
    credentials: CredentialStorePort
    registry: RepositoryRegistryStorePort
    sweep_runs: SweepRunStorePort | None = None
    clone_runs: CloneRunStorePort | None = None


def require_operator_services(request: Request) -> OperatorServices:
    """Pull the operator bundle off app state. 503 when the variant omits it."""
    services = getattr(request.app.state, "operator_services", None)
    if not isinstance(services, OperatorServices):
        raise HTTPException(status_code=503, detail="operator services not configured")
    return services


@runtime_checkable
class OperatorSecretStorePort(Protocol):
    """Operator-scoped secrets. Ciphertext in, plaintext out, never logged."""

    async def put(self, operator_id: str, name: str, plaintext: bytes) -> None:
        """Encrypt under the operator key and upsert. Replays rotate in place."""
        ...

    async def fetch_plaintext(self, operator_id: str, name: str) -> bytes | None:
        """Decrypt one secret for in-memory use. None on absence."""
        ...


@runtime_checkable
class SignupPort(Protocol):
    """Empty-state bootstrap. Operator plus root credential, nothing else."""

    async def signup(
        self,
        operator: Operator,
        root_salt_hex: str,
        root_hash_hex: str,
    ) -> None:
        """Create the operator row and its root credential together."""
        ...


@dataclass(frozen=True)
class BffServices:
    """Auth bundle: operator ports plus session key, secret store, and limiter."""

    operators: OperatorStorePort
    tenants: TenantStorePort
    users: UserStorePort
    memberships: MembershipStorePort
    signup: SignupPort
    session_secret: bytes
    session_ttl_s: int
    ticket_ttl_s: int
    operator_secrets: OperatorSecretStorePort
    jwks: JwksCache
    limiter: AsyncLimiter


def require_bff_services(request: Request) -> BffServices:
    """Pull the auth bundle off app state. 503 when the variant omits it."""
    services = getattr(request.app.state, "bff_services", None)
    if not isinstance(services, BffServices):
        raise HTTPException(status_code=503, detail="auth services not configured")
    return services


__all__ = [
    "BffServices",
    "MembershipStorePort",
    "OperatorSecretStorePort",
    "OperatorServices",
    "OperatorStorePort",
    "SignupPort",
    "TenantStorePort",
    "UserStorePort",
    "require_bff_services",
    "require_operator_services",
]
