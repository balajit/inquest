"""In-memory operator fakes. Tests only; never importable from src.

Fakes mirror the Db store/repository contracts, including default-move on
grants and cross-operator replay guards, so route tests prove behavior the
real stores also enforce.
"""

from __future__ import annotations

from datetime import datetime

from inquest.operator.applications import ApplicationProfile, RepoCandidate
from inquest.operator.auth import LocalCredential
from inquest.operator.credentials import CredentialSummary
from inquest.operator.datasources import TenantDatasource
from inquest.operator.model import Membership, Operator, OperatorUser, Tenant
from inquest.registry.model import RepositoryDetails


class FakeOperators:
    """In-memory operators keyed by id, with root credential state."""

    def __init__(self) -> None:
        self.rows: dict[str, Operator] = {}
        self.credentials: dict[str, LocalCredential] = {}

    async def put(self, operator: Operator) -> Operator:
        self.rows[operator.id] = operator
        return operator

    async def get(self, operator_id: str) -> Operator | None:
        return self.rows.get(operator_id)

    async def count(self) -> int:
        return len(self.rows)

    async def sole(self) -> Operator | None:
        if len(self.rows) != 1:
            return None
        return next(iter(self.rows.values()))

    async def list(self) -> list[Operator]:
        return sorted(self.rows.values(), key=lambda row: row.id)

    async def find_by_external(self, subject: str, issuer: str) -> Operator | None:
        if not subject or not issuer:
            return None
        for row in self.rows.values():
            if row.external_subject == subject and row.external_issuer == issuer:
                return row
        return None

    async def get_local_credential(self, operator_id: str) -> LocalCredential | None:
        if operator_id not in self.rows:
            return None
        return self.credentials.get(operator_id, LocalCredential())

    async def set_local_credential(self, operator_id: str, salt_hex: str, hash_hex: str) -> bool:
        if operator_id not in self.rows:
            return False
        self.credentials[operator_id] = LocalCredential(salt_hex=salt_hex, hash_hex=hash_hex)
        return True

    async def clear_local_credential(self, operator_id: str) -> bool:
        current = self.credentials.get(operator_id, LocalCredential())
        if operator_id not in self.rows or not current.hash_hex:
            return False
        self.credentials[operator_id] = LocalCredential(local_disabled=current.local_disabled)
        return True

    async def update_attempts(
        self, operator_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        if operator_id not in self.rows:
            return False
        current = self.credentials.get(operator_id, LocalCredential())
        self.credentials[operator_id] = LocalCredential(
            salt_hex=current.salt_hex,
            hash_hex=current.hash_hex,
            failed_attempts=attempts,
            locked_until=locked_until,
            local_disabled=current.local_disabled,
        )
        return True

    async def set_local_disabled(self, operator_id: str, disabled: bool) -> bool:
        if operator_id not in self.rows:
            return False
        current = self.credentials.get(operator_id, LocalCredential())
        self.credentials[operator_id] = LocalCredential(
            salt_hex=current.salt_hex,
            hash_hex=current.hash_hex,
            failed_attempts=current.failed_attempts,
            locked_until=current.locked_until,
            local_disabled=disabled,
        )
        return True


class FakeTenants:
    """In-memory tenants keyed by natural key."""

    def __init__(self) -> None:
        self.rows: dict[str, Tenant] = {}

    async def get(self, tenant_id: str) -> Tenant | None:
        return self.rows.get(tenant_id)

    async def create(self, tenant: Tenant) -> Tenant:
        existing = self.rows.get(tenant.tenant_id)
        if existing is not None:
            if existing.operator_id != tenant.operator_id:
                raise ValueError(f"tenant owned by another operator: {tenant.tenant_id}")
            return existing
        self.rows[tenant.tenant_id] = tenant
        return tenant

    async def list_for_operator(self, operator_id: str) -> list[Tenant]:
        return sorted(
            (row for row in self.rows.values() if row.operator_id == operator_id),
            key=lambda row: row.tenant_id,
        )

    async def list_all(self) -> list[Tenant]:
        """Every tenant. System loops only, never a route."""
        return sorted(self.rows.values(), key=lambda row: row.tenant_id)

    async def set_profile(
        self, tenant_id: str, display_name: str | None, contact: str | None
    ) -> Tenant | None:
        row = self.rows.get(tenant_id)
        if row is None:
            return None
        updated = Tenant(
            tenant_id=row.tenant_id,
            operator_id=row.operator_id,
            display_name=row.display_name if display_name is None else display_name,
            contact=row.contact if contact is None else contact,
            status=row.status,
        )
        self.rows[tenant_id] = updated
        return updated


class FakeApplications:
    """In-memory applications keyed by (tenant_id, name)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], ApplicationProfile] = {}

    async def put(self, profile: ApplicationProfile) -> ApplicationProfile:
        self.rows[(profile.tenant_id, profile.name)] = profile
        return profile

    async def get(self, tenant_id: str, name: str) -> ApplicationProfile | None:
        return self.rows.get((tenant_id, name))

    async def list_for_tenant(self, tenant_id: str) -> list[ApplicationProfile]:
        return sorted(
            (row for (tid, _), row in self.rows.items() if tid == tenant_id),
            key=lambda row: row.name,
        )

    async def delete(self, tenant_id: str, name: str) -> bool:
        return self.rows.pop((tenant_id, name), None) is not None


class FakeCandidates:
    """In-memory repo candidates keyed by (tenant_id, profile_name, repo_root)."""

    _IN_FLIGHT = ("queued", "cloning", "analyzing")

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], RepoCandidate] = {}

    async def upsert_known(
        self,
        tenant_id: str,
        profile_name: str,
        org: str,
        entries: tuple[tuple[str, str, str], ...],
    ) -> dict[str, int]:
        seen = {root for root, _, _ in entries}
        new = 0
        for repo_root, display_root, remote_id in entries:
            key = (tenant_id, profile_name, repo_root)
            row = self.rows.get(key)
            if row is None:
                self.rows[key] = RepoCandidate(
                    tenant_id=tenant_id,
                    profile_name=profile_name,
                    repo_root=repo_root,
                    display_root=display_root,
                    org=org,
                    remote_id=remote_id,
                )
                new += 1
            else:
                self.rows[key] = row.model_copy(
                    update={"display_root": display_root, "remote_id": remote_id}
                )
        stale = 0
        for (tid, profile, root), row in list(self.rows.items()):
            if (
                tid == tenant_id
                and profile == profile_name
                and row.org == org
                and root not in seen
                and row.stage not in self._IN_FLIGHT
                and row.stage != "stale"
            ):
                self.rows[(tid, profile, root)] = row.model_copy(update={"stage": "stale"})
                stale += 1
        return {"known": len(seen), "new": new, "stale": stale}

    def _scoped(
        self, tenant_id: str, profile_name: str
    ) -> list[tuple[tuple[str, str, str], RepoCandidate]]:
        return sorted(
            (
                (key, row)
                for key, row in self.rows.items()
                if key[0] == tenant_id and key[1] == profile_name
            ),
            key=lambda item: (item[1].org, item[1].repo_root),
        )

    async def list_for_profile(self, tenant_id: str, profile_name: str) -> list[RepoCandidate]:
        return [row for _, row in self._scoped(tenant_id, profile_name)]

    async def set_selected(
        self,
        tenant_id: str,
        profile_name: str,
        roots: tuple[str, ...] | None,
        org: str | None,
        value: bool,
    ) -> int:
        changed = 0
        for key, row in self._scoped(tenant_id, profile_name):
            if row.stage in self._IN_FLIGHT:
                continue
            if roots is not None:
                if row.repo_root not in roots:
                    continue
            else:
                if org is not None and row.org != org:
                    continue
                if row.stage == "done" and row.outcome == "captured":
                    continue
            if row.selected != value:
                self.rows[key] = row.model_copy(update={"selected": value})
                changed += 1
        return changed

    async def claim_for_run(
        self, tenant_id: str, profile_name: str, roots: tuple[str, ...] | None
    ) -> list[RepoCandidate]:
        claimed = []
        for key, row in self._scoped(tenant_id, profile_name):
            if not row.selected or row.stage in self._IN_FLIGHT:
                continue
            if roots is not None and row.repo_root not in roots:
                continue
            updated = row.model_copy(update={"stage": "queued", "outcome": "", "detail": ""})
            self.rows[key] = updated
            claimed.append(updated)
        return claimed

    async def advance_stage(
        self,
        tenant_id: str,
        profile_name: str,
        repo_root: str,
        stage: str,
        outcome: str = "",
        detail: str = "",
    ) -> bool:
        key = (tenant_id, profile_name, repo_root)
        row = self.rows.get(key)
        if row is None:
            return False
        self.rows[key] = row.model_copy(
            update={"stage": stage, "outcome": outcome, "detail": detail}
        )
        return True

    async def delete_for_profile(self, tenant_id: str, profile_name: str) -> int:
        doomed = [key for key in self.rows if key[0] == tenant_id and key[1] == profile_name]
        for key in doomed:
            del self.rows[key]
        return len(doomed)

    async def delete_for_org(self, tenant_id: str, profile_name: str, org: str) -> int:
        doomed = [
            key
            for key, row in self.rows.items()
            if key[0] == tenant_id and key[1] == profile_name and row.org == org
        ]
        for key in doomed:
            del self.rows[key]
        return len(doomed)


class FakeCredentials:
    """In-memory encrypted credentials. Plaintext never leaves put/fetch."""

    def __init__(self, db_supported: bool = True) -> None:
        self.rows: dict[tuple[str, str], tuple[str, bytes, tuple[str, ...]]] = {}
        self._db_supported = db_supported

    async def put(
        self,
        tenant_id: str,
        name: str,
        provider: str,
        plaintext: bytes,
        scopes: tuple[str, ...],
    ) -> None:
        if not plaintext:
            raise ValueError("refusing to store empty credential")
        self.rows[(tenant_id, name)] = (provider, plaintext, scopes)

    async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
        stored = self.rows.get((tenant_id, name))
        return stored[1] if stored is not None else None

    async def provider_of(self, tenant_id: str, name: str) -> str | None:
        stored = self.rows.get((tenant_id, name))
        return stored[0] if stored is not None else None

    def supports_provider(self, provider: str) -> bool:
        if provider == "db":
            return self._db_supported
        return True

    async def revoke(self, tenant_id: str, name: str) -> bool:
        return self.rows.pop((tenant_id, name), None) is not None

    async def list_summaries(self, tenant_id: str) -> list[CredentialSummary]:
        return sorted(
            (
                CredentialSummary(name=name, provider=provider, scopes=scopes)
                for (tid, name), (provider, _, scopes) in self.rows.items()
                if tid == tenant_id
            ),
            key=lambda item: item.name,
        )


class FakeRegistry:
    """In-memory captured repos keyed by (tenant_id, repo_root)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], RepositoryDetails] = {}

    async def get(self, tenant_id: str, repo_root: str) -> RepositoryDetails | None:
        return self.rows.get((tenant_id, repo_root))

    async def list_for_tenant(self, tenant_id: str) -> list[RepositoryDetails]:
        return sorted(
            (row for (tid, _), row in self.rows.items() if tid == tenant_id),
            key=lambda row: row.repo_root,
        )

    async def record(self, entry: RepositoryDetails) -> RepositoryDetails:
        self.rows[(entry.tenant_id, entry.repo_root)] = entry
        return entry


class FakeDatasourceCatalog:
    """In-memory tenant datasource definitions keyed by (tenant_id, datasource_id)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], TenantDatasource] = {}

    async def put(self, entry: TenantDatasource) -> TenantDatasource:
        self.rows[(entry.tenant_id, entry.datasource_id)] = entry
        return entry

    async def get(self, tenant_id: str, datasource_id: str) -> TenantDatasource | None:
        return self.rows.get((tenant_id, datasource_id))

    async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]:
        return sorted(
            (row for (tid, _), row in self.rows.items() if tid == tenant_id),
            key=lambda row: row.datasource_id,
        )

    async def delete(self, tenant_id: str, datasource_id: str) -> bool:
        return self.rows.pop((tenant_id, datasource_id), None) is not None

    async def set_verified(
        self, tenant_id: str, datasource_id: str, verified: bool
    ) -> TenantDatasource | None:
        row = self.rows.get((tenant_id, datasource_id))
        if row is None:
            return None
        updated = row.model_copy(update={"verified": verified})
        self.rows[(tenant_id, datasource_id)] = updated
        return updated


class FakeSignup:
    """Root-only bootstrap fake. Operator plus root credential, nothing else."""

    def __init__(self, operators: FakeOperators) -> None:
        self._operators = operators

    async def signup(
        self,
        operator: Operator,
        root_salt_hex: str,
        root_hash_hex: str,
    ) -> None:
        """Create the operator row and its root credential together."""
        await self._operators.put(operator)
        await self._operators.set_local_credential(operator.id, root_salt_hex, root_hash_hex)


class FakeUsers:
    """In-memory users keyed by natural key."""

    def __init__(self) -> None:
        self.rows: dict[str, OperatorUser] = {}
        self.credentials: dict[str, LocalCredential] = {}

    async def ensure(self, user: OperatorUser) -> OperatorUser:
        existing = self.rows.get(user.user_id)
        if existing is not None:
            if existing.operator_id != user.operator_id:
                raise ValueError(f"user owned by another operator: {user.user_id}")
            return existing
        self.rows[user.user_id] = user
        return user

    async def get(self, user_id: str) -> OperatorUser | None:
        return self.rows.get(user_id)

    async def get_by_external(self, subject: str, issuer: str) -> OperatorUser | None:
        if not subject or not issuer:
            return None
        for row in self.rows.values():
            if row.external_subject == subject and row.external_issuer == issuer:
                return row
        return None

    async def set_external(self, user_id: str, subject: str, issuer: str) -> OperatorUser | None:
        row = self.rows.get(user_id)
        if row is None:
            return None
        updated = OperatorUser(
            user_id=row.user_id,
            operator_id=row.operator_id,
            display_name=row.display_name,
            contact=row.contact,
            external_subject=subject,
            external_issuer=issuer,
        )
        self.rows[user_id] = updated
        return updated

    async def list_for_operator(self, operator_id: str) -> list[OperatorUser]:
        return sorted(
            (row for row in self.rows.values() if row.operator_id == operator_id),
            key=lambda row: row.user_id,
        )

    async def clear_external(self, user_id: str) -> bool:
        """Unlink one user's IdP subject. False when unknown or already unlinked."""
        row = self.rows.get(user_id)
        if row is None or (not row.external_subject and not row.external_issuer):
            return False
        self.rows[user_id] = OperatorUser(
            user_id=row.user_id,
            operator_id=row.operator_id,
            display_name=row.display_name,
            contact=row.contact,
        )
        return True

    async def set_profile(
        self, user_id: str, display_name: str | None, contact: str | None
    ) -> OperatorUser | None:
        row = self.rows.get(user_id)
        if row is None:
            return None
        updated = OperatorUser(
            user_id=row.user_id,
            operator_id=row.operator_id,
            display_name=row.display_name if display_name is None else display_name,
            contact=row.contact if contact is None else contact,
            external_subject=row.external_subject,
            external_issuer=row.external_issuer,
        )
        self.rows[user_id] = updated
        return updated

    async def get_local_credential(self, user_id: str) -> LocalCredential | None:
        if user_id not in self.rows:
            return None
        return self.credentials.get(user_id, LocalCredential())

    async def set_local_credential(self, user_id: str, salt_hex: str, hash_hex: str) -> bool:
        if user_id not in self.rows:
            return False
        self.credentials[user_id] = LocalCredential(salt_hex=salt_hex, hash_hex=hash_hex)
        return True

    async def clear_local_credential(self, user_id: str) -> bool:
        current = self.credentials.get(user_id, LocalCredential())
        if user_id not in self.rows or not current.hash_hex:
            return False
        self.credentials[user_id] = LocalCredential(local_disabled=current.local_disabled)
        return True

    async def update_attempts(
        self, user_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        if user_id not in self.rows:
            return False
        current = self.credentials.get(user_id, LocalCredential())
        self.credentials[user_id] = LocalCredential(
            salt_hex=current.salt_hex,
            hash_hex=current.hash_hex,
            failed_attempts=attempts,
            locked_until=locked_until,
            local_disabled=current.local_disabled,
        )
        return True

    async def set_local_disabled(self, user_id: str, disabled: bool) -> bool:
        if user_id not in self.rows:
            return False
        current = self.credentials.get(user_id, LocalCredential())
        self.credentials[user_id] = LocalCredential(
            salt_hex=current.salt_hex,
            hash_hex=current.hash_hex,
            failed_attempts=current.failed_attempts,
            locked_until=current.locked_until,
            local_disabled=disabled,
        )
        return True


class FakeMemberships:
    """In-memory grants with default-move semantics matching the repository."""

    def __init__(self) -> None:
        self.rows: list[Membership] = []

    async def grant(self, membership: Membership) -> Membership:
        if not membership.reason.strip():
            raise ValueError("grant reason is required")
        if membership.is_default:
            moved: list[Membership] = []
            for row in self.rows:
                if row.user_id == membership.user_id and row.is_default and row.revoked_at is None:
                    moved.append(
                        Membership(
                            tenant_id=row.tenant_id,
                            user_id=row.user_id,
                            is_admin=row.is_admin,
                            is_default=False,
                            granted_by=row.granted_by,
                            reason=row.reason,
                            revoked_at=row.revoked_at,
                        )
                    )
                else:
                    moved.append(row)
            self.rows = moved
        self.rows.append(membership)
        return membership

    async def revoke(self, tenant_id: str, user_id: str) -> bool:
        for index, row in enumerate(self.rows):
            if row.tenant_id == tenant_id and row.user_id == user_id and row.revoked_at is None:
                from datetime import UTC, datetime

                self.rows[index] = Membership(
                    tenant_id=row.tenant_id,
                    user_id=row.user_id,
                    is_admin=row.is_admin,
                    is_default=row.is_default,
                    granted_by=row.granted_by,
                    reason=row.reason,
                    revoked_at=datetime.now(UTC),
                )
                return True
        return False

    async def list_for_user(self, user_id: str) -> list[Membership]:
        return [row for row in self.rows if row.user_id == user_id]

    async def list_for_tenant(self, tenant_id: str) -> list[Membership]:
        return [row for row in self.rows if row.tenant_id == tenant_id]


class FakeOperatorSecrets:
    """In-memory operator secrets. Plaintext in memory; the Db side encrypts."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], bytes] = {}

    async def put(self, operator_id: str, name: str, plaintext: bytes) -> None:
        if not plaintext:
            raise ValueError("refusing to store empty secret")
        self.rows[(operator_id, name)] = plaintext

    async def fetch_plaintext(self, operator_id: str, name: str) -> bytes | None:
        return self.rows.get((operator_id, name))


__all__ = [
    "FakeMemberships",
    "FakeOperatorSecrets",
    "FakeOperators",
    "FakeSignup",
    "FakeTenants",
    "FakeUsers",
]
