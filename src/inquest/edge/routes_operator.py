"""Operator routes. Thin delegation: validate, authorize, call the store.

Hierarchy is structural, never conventional: tenants and users carry the
owning operator id in their rows, the nested paths require it, and every
membership write passes the granter through ``authorize_grant`` — tenant
admins inside their own tenant, the operator root anywhere. Reads by natural
key stay global; writes and listings are operator-scoped.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import SecretStr

from inquest.code_intel.capabilities import scan_repo_capabilities
from inquest.code_intel.db_mapping import build_proposal
from inquest.code_intel.facts import CodeFactsRequest, CodeFactsService
from inquest.code_intel.java.db_mapping import (
    JavaDbMappingDocument,
    JavaDbMappingRequest,
    extract_java_mappings,
)
from inquest.code_intel.java.entity_binding import EntityBindingRequest, bind_entity_tables
from inquest.code_intel.model import RevisionScope
from inquest.code_intel.python.db_mapping import (
    PythonDbMappingDocument,
    PythonDbMappingRequest,
    extract_python_mappings,
)
from inquest.code_intel.route_signals import has_route_signal
from inquest.code_intel.service_names import extract_service_names
from inquest.code_intel.spring.datasources import extract_named_datasources
from inquest.code_intel.tables import (
    CodeTableLinkRequest,
    CodeTableLinkService,
    KeyTableRank,
    rank_key_tables,
)
from inquest.edge.deps import require_services
from inquest.edge.enforcement import (
    require_actor,
    require_operator,
    require_session,
    require_tenant,
)
from inquest.edge.models_bff import (
    ChangeCredentialBody,
    SetCredentialBody,
    SetLocalDisabledBody,
)
from inquest.edge.models_operator import (
    AdoptBlock,
    AdoptBody,
    AdoptReport,
    ApplicationSaveResult,
    ApproveDatasourceBody,
    CandidateRead,
    CaptureInventoryBody,
    CaptureRepoBody,
    CreateApplicationBody,
    CreateTenantBody,
    CreateUserBody,
    CredentialSummary,
    DatasourceFailuresRead,
    DatasourceSignalRead,
    DatasourceSignalsReport,
    EnsureOperatorBody,
    GrantMembershipBody,
    InventoryOrg,
    InventoryRepo,
    InventoryResult,
    KeyTableEntry,
    KeyTablesBody,
    KeyTablesReport,
    OperatorDetail,
    OperatorUserDetail,
    OrgCaptureBody,
    OrgEnumerateReport,
    OrgRepoOutcome,
    OrgRunStatus,
    PatchApplicationBody,
    PatchOperatorBody,
    PatchRepoBody,
    PatchTenantBody,
    PatchUserBody,
    ProcessBody,
    ProposeDatasourceBody,
    RecomputeReport,
    ResolveSessionBody,
    RevokeMembershipBody,
    SampleResult,
    ScanRepoBody,
    ScanReport,
    SchemaMapProposal,
    SelectCandidatesBody,
    ServiceNameProposal,
    SetOperatorSecretBody,
    SubmitCredentialBody,
    SweepProgress,
    SweepRunRead,
    SweepState,
    TenantDatasourceBody,
    TenantDatasourceConnectionRead,
    TenantDatasourceRead,
    VerifyDatasourceBody,
    VerifyTenantDatasourceBody,
)
from inquest.edge.operator_deps import OperatorServices, require_operator_services
from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.applications import (
    ApplicationProfile,
    DatasourceBinding,
    Finding,
    decode_binding,
    encode_binding,
    validate_application,
    validate_bindings,
    validate_repo_datasources,
)
from inquest.operator.auth import hash_password, verify_password
from inquest.operator.credentials import (
    DatabaseBackendMissingError,
    DatabaseCredentialError,
    DatabaseProber,
    receive_database_credential,
    receive_token,
)
from inquest.operator.datasources import (
    TenantDatasource,
    ensure_catalog_entries,
    ensure_named_entries,
    resolve_connection,
    resolve_dsn,
)
from inquest.operator.github import GitHubClient, GitHubError
from inquest.operator.model import (
    AccessReason,
    Membership,
    MembershipRole,
    Operator,
    OperatorAccessError,
    OperatorUser,
    SessionContext,
    Tenant,
    authorize_grant,
    resolve_session,
)
from inquest.operator.org_capture import (
    OrgCaptureRun,
    ephemeral_branch_dir,
    get_run,
    mine_provisional,
    run_org_capture,
    run_selected_capture,
    start_run_record,
    sweep_ephemeral_checkouts,
)
from inquest.operator.poller import PollerDeps, PollTarget, sample_target
from inquest.operator.sso import check_sso_config
from inquest.operator.sweep import (
    DatasourceSweepRun,
    cancel_sweep,
    configuration_key,
    get_sweep_run,
    register_sweep_task,
    run_datasource_sweep,
    start_sweep_record,
    sweep_summary_for,
)
from inquest.profiles.grants import Grant
from inquest.profiles.probes import ProbeStatus
from inquest.registry.assembly import onboard_repository
from inquest.registry.model import RepositoryDetails
from inquest.registry.resolve import (
    mark_adopted,
    partition_adoptable,
    refresh_kind,
    refresh_provisional_row,
    resolve_registry,
)
from inquest.runtime.checkout import read_checkout
from inquest.runtime.clone_lock import CloneBusy, hold_clone_lock
from inquest.runtime.db import (
    DatabaseCatalogRequest,
    DatabaseDialect,
    DatasourceRef,
    StoredCatalog,
)
from inquest.runtime.git_clone import (
    CloneAuthFailed,
    CloneFailed,
    ClonePort,
    CloneTimeout,
    checkout_dir,
    clone_base,
    read_revision,
)
from inquest.runtime.probes import run_database_probe
from inquest.runtime.signals import activity_from_snapshot

logger = get_logger(__name__)

router = APIRouter(prefix="/v1/operator", tags=["operator"])


def compose_tenant_id(prefix: str, entered: str) -> str:
    """Final tenant id is the operator prefix plus the entered suffix.

    The dash lives in the stored prefix (e.g. ``Apple-``); a prefix without
    one gains it so ``Apple`` + ``billing`` still yields ``Apple-billing``.
    """
    clean = entered.strip()
    if not clean:
        raise ValueError("entered tenant suffix is blank")
    stem = prefix if prefix.endswith("-") else f"{prefix}-"
    return f"{stem}{clean}"


async def _authorize_route(
    request: Request, operator_id: str, target_tenant_id: str, granter_id: str
) -> None:
    """Run the domain grant rule with the granter's live rows. 403 on refusal."""
    services = require_operator_services(request)
    if granter_id == operator_id:
        rows: tuple[Membership, ...] = ()
    else:
        rows = tuple(await services.memberships.list_for_user(granter_id))
    authorize_grant(granter_id, target_tenant_id, rows, operator_id)


@router.post("", response_model=Operator, status_code=201)
@traced("edge.operator.ensure")
@timed("edge.operator.ensure")
async def ensure_operator(request: Request, body: EnsureOperatorBody) -> Operator:
    """Ensure one operator, capturing its tenant prefix. Root sessions only."""
    session = require_session(request)
    if not session.is_root:
        raise OperatorAccessError(AccessReason.NOT_A_MEMBER)
    services = require_operator_services(request)
    logger.debug("operator ensure requested id=%s", body.id)
    stored = await services.operators.put(
        Operator(
            id=body.id,
            display_name=body.display_name,
            contact=body.contact,
            tenant_prefix=body.tenant_prefix,
        )
    )
    logger.info("operator ensured id=%s prefix=%s", stored.id, stored.tenant_prefix)
    return stored


@router.post("/{operator_id}/tenants", response_model=Tenant, status_code=201)
@traced("edge.operator.tenant.create")
@timed("edge.operator.tenant.create")
async def create_tenant(request: Request, operator_id: str, body: CreateTenantBody) -> Tenant:
    """Create one tenant under the path operator. Id is composed server-side.

    Tenant creation is never independent: the operator must exist and carry
    a prefix. Replays of the same composed id return the recorded row.
    """
    await require_operator(request, operator_id)
    services = require_operator_services(request)
    operator = await services.operators.get(operator_id)
    if operator is None:
        raise HTTPException(status_code=404, detail=f"unknown operator: {operator_id}")
    if not operator.tenant_prefix:
        raise HTTPException(
            status_code=400,
            detail=f"operator has no tenant prefix: {operator_id}",
        )
    try:
        tenant_id = compose_tenant_id(operator.tenant_prefix, body.entered)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.debug(
        "operator tenant create requested operator_id=%s tenant_id=%s",
        operator_id,
        tenant_id,
    )
    stored = await services.tenants.create(
        Tenant(
            tenant_id=tenant_id,
            operator_id=operator_id,
            display_name=body.display_name,
            contact=body.contact,
        )
    )
    logger.info("operator tenant created tenant_id=%s", stored.tenant_id)
    return stored


@router.get("/tenants/{tenant_id}", response_model=Tenant)
@traced("edge.operator.tenant.get")
@timed("edge.operator.tenant.get")
async def get_tenant(request: Request, tenant_id: str) -> Tenant:
    """Return one tenant, or 404 when never created."""
    services = require_operator_services(request)
    stored = await services.tenants.get(tenant_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    return stored


@router.patch("/{operator_id}/tenants/{tenant_id}", response_model=Tenant)
@traced("edge.operator.tenant.patch")
@timed("edge.operator.tenant.patch")
async def patch_tenant(
    request: Request, operator_id: str, tenant_id: str, body: PatchTenantBody
) -> Tenant:
    """Update one tenant's display name and contact. Id and owner never change."""
    await require_operator(request, operator_id)
    services = require_operator_services(request)
    stored = await services.tenants.get(tenant_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    if stored.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    updated = await services.tenants.set_profile(tenant_id, body.display_name, body.contact)
    assert updated is not None
    logger.info("operator tenant updated tenant_id=%s", tenant_id)
    return updated


_APPLICATION_STATUSES = frozenset({"draft", "active", "suspended", "archived"})


async def _check_credential(services: OperatorServices, tenant_id: str, credential: str) -> None:
    """Fail fast when a profile names a credential that is not stored."""
    if not credential:
        return
    rows = await services.credentials.list_summaries(tenant_id)
    if credential not in {row.name for row in rows}:
        raise HTTPException(status_code=400, detail=f"unknown credential: {credential}")


def _normalize_org(entry: str) -> str:
    """Bare provider login from a typed org entry. Empty when unusable.

    Full URLs reduce to their single login segment; anything that does not
    reduce to one login (org/repo paths, garbage) is rejected by the caller,
    never guessed.
    """
    raw = entry.strip()
    if "://" in raw:
        _, _, raw = raw.partition("://")
    if "/" in raw:
        head, _, tail = raw.partition("/")
        if "." not in head:
            return ""
        raw = tail
    raw = raw.strip().strip("/").lower()
    if not raw or "/" in raw or " " in raw or "@" in raw:
        return ""
    return raw


def _normalize_orgs(entries: list[str] | None) -> tuple[str, ...]:
    """Bare logins for a profile's claimed orgs. 400 on the first bad entry."""
    normalized: list[str] = []
    for entry in entries or ():
        login = _normalize_org(entry)
        if not login:
            raise HTTPException(status_code=400, detail=f"org names one provider login: {entry}")
        if login not in normalized:
            normalized.append(login)
    return tuple(normalized)


async def _enumerate_org_inline(
    services: OperatorServices,
    github: GitHubClient,
    tenant_id: str,
    profile_name: str,
    org: str,
    credential_name: str,
) -> OrgEnumerateReport:
    """Snapshot one org's repos into candidates. Errors report, never raise.

    The profile save that calls this always succeeds; enumeration is best
    effort with a typed reason per org.
    """
    if not credential_name:
        return OrgEnumerateReport(org=org, error="no credential stored on the profile")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, credential_name)
    if plaintext is None:
        return OrgEnumerateReport(org=org, error=f"unknown credential: {credential_name}")
    token = SecretStr(plaintext.decode("utf-8", errors="replace"))
    try:
        members, truncated = await github.list_repos(token, org)
    except GitHubError as exc:
        logger.warning(
            "inline org enumeration failed tenant_id=%s profile=%s org=%s",
            tenant_id,
            profile_name,
            org,
            exc_info=True,
        )
        return OrgEnumerateReport(org=org, error=str(exc)[:200])
    entries = tuple(
        (
            member.full_name.strip().lower().strip("/"),
            member.full_name.strip().strip("/"),
            member.remote_id,
        )
        for member in members
        if member.full_name.strip()
    )
    counts = await services.candidates.upsert_known(tenant_id, profile_name, org, entries)
    return OrgEnumerateReport(
        org=org,
        known=counts["known"],
        new=counts["new"],
        stale=counts["stale"],
        truncated=bool(truncated),
    )


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications",
    response_model=ApplicationSaveResult,
    status_code=201,
)
@traced("edge.operator.application.create")
@timed("edge.operator.application.create")
async def create_application(
    request: Request, operator_id: str, tenant_id: str, body: CreateApplicationBody
) -> ApplicationSaveResult:
    """Onboard one application under the path tenant. Admins and root only.

    Claimed orgs enumerate inline: the save stores the claim, lists each
    org's repos, persists the snapshots, and returns both. Enumeration is
    best effort per org and never fails the save.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="application name must be non-blank")
    await _check_credential(services, tenant_id, body.credential.strip())
    orgs = _normalize_orgs(body.orgs)
    stored = await services.applications.put(
        ApplicationProfile(
            tenant_id=tenant_id,
            name=name,
            repos=tuple(body.repos),
            services=tuple(body.services),
            systems=tuple(body.systems),
            owner_team=body.owner_team,
            contact=body.contact,
            credential=body.credential.strip(),
            orgs=orgs,
        )
    )
    logger.info("operator application created tenant_id=%s name=%s", tenant_id, name)
    enumerated = [
        await _enumerate_org_inline(
            services,
            require_github_client(request),
            tenant_id,
            name,
            org,
            stored.credential,
        )
        for org in orgs
    ]
    return ApplicationSaveResult(**stored.model_dump(), enumerated=enumerated)


@router.get(
    "/{operator_id}/tenants/{tenant_id}/applications",
    response_model=list[ApplicationProfile],
)
@traced("edge.operator.application.list")
@timed("edge.operator.application.list")
async def list_applications(
    request: Request, operator_id: str, tenant_id: str
) -> list[ApplicationProfile]:
    """List one tenant's applications. Members read; admins and root onboard."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    return await services.applications.list_for_tenant(tenant_id)


@router.post("/{operator_id}/users", response_model=OperatorUserDetail, status_code=201)
@traced("edge.operator.user.create")
@timed("edge.operator.user.create")
async def create_user(
    request: Request, operator_id: str, body: CreateUserBody
) -> OperatorUserDetail:
    """Create one user under the path operator with its first membership.

    Creation implies first membership: the user row and its first grant are
    written together, so no bare suspended user can exist. The target tenant
    must belong to the same operator, and the granter must be that tenant's
    admin or the operator root.
    """
    await require_operator(request, operator_id)
    require_actor(request, body.granted_by)
    services = require_operator_services(request)
    operator = await services.operators.get(operator_id)
    if operator is None:
        raise HTTPException(status_code=404, detail=f"unknown operator: {operator_id}")
    tenant = await services.tenants.get(body.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {body.tenant_id}")
    if tenant.operator_id != operator_id:
        raise HTTPException(
            status_code=400,
            detail=f"tenant owned by another operator: {body.tenant_id}",
        )
    if body.user_id == operator_id:
        raise HTTPException(
            status_code=400,
            detail=f"user id must not equal the operator id: {body.user_id}",
        )
    if bool(body.external_subject) != bool(body.external_issuer):
        raise HTTPException(
            status_code=400,
            detail="sso binding needs both subject and issuer, or neither",
        )
    if body.external_subject:
        if (
            body.external_subject == operator.external_subject
            and body.external_issuer == operator.external_issuer
        ):
            raise HTTPException(
                status_code=409,
                detail="subject already binds the operator root",
            )
        taken = await services.users.get_by_external(body.external_subject, body.external_issuer)
        if taken is not None:
            raise HTTPException(
                status_code=409,
                detail=f"subject already bound to user: {taken.user_id}",
            )
    await _authorize_route(request, operator_id, body.tenant_id, body.granted_by)
    logger.debug(
        "operator user create requested operator_id=%s user_id=%s tenant_id=%s",
        operator_id,
        body.user_id,
        body.tenant_id,
    )
    stored = await services.users.ensure(
        OperatorUser(
            user_id=body.user_id,
            operator_id=operator_id,
            display_name=body.display_name,
            contact=body.contact,
            external_subject=body.external_subject,
            external_issuer=body.external_issuer,
        )
    )
    granted = await services.memberships.grant(
        Membership(
            tenant_id=body.tenant_id,
            user_id=body.user_id,
            is_admin=body.is_admin,
            is_default=body.is_default,
            granted_by=body.granted_by,
            reason=body.reason,
        )
    )
    logger.info("operator user created user_id=%s tenant_id=%s", stored.user_id, granted.tenant_id)
    rows = await services.memberships.list_for_user(stored.user_id)
    return OperatorUserDetail(user=stored, memberships=rows)


@router.get("/users/{user_id}", response_model=OperatorUser)
@traced("edge.operator.user.get")
@timed("edge.operator.user.get")
async def get_user(request: Request, user_id: str) -> OperatorUser:
    """Return one user, or 404 when never seen."""
    services = require_operator_services(request)
    stored = await services.users.get(user_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown user: {user_id}")
    return stored


@router.patch("/{operator_id}/users/{user_id}", response_model=OperatorUser)
@traced("edge.operator.user.patch")
@timed("edge.operator.user.patch")
async def patch_user(
    request: Request, operator_id: str, user_id: str, body: PatchUserBody
) -> OperatorUser:
    """Update one user's display name and contact. Id and owner never change."""
    await require_operator(request, operator_id)
    services = require_operator_services(request)
    stored = await services.users.get(user_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown user: {user_id}")
    if stored.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown user: {user_id}")
    updated = await services.users.set_profile(user_id, body.display_name, body.contact)
    assert updated is not None
    logger.info("operator user updated user_id=%s", user_id)
    return updated


def require_clone_port(request: Request) -> ClonePort:
    """Checkout ability. Tests override via app state."""
    port: ClonePort | None = getattr(request.app.state, "clone_port", None)
    if port is None:
        from inquest.runtime.git_clone import GitCliCloner

        return GitCliCloner()
    return port


def require_github_client(request: Request) -> GitHubClient:
    """Shared provider client. Tests override via app state."""
    client: GitHubClient | None = getattr(request.app.state, "github_client", None)
    if client is None:
        return GitHubClient()
    return client


_DB_INTAKE_PROBE_TIMEOUT_S = 10.0
"""Bounded SELECT 1 budget for database credential intake."""

_DSN_DIALECTS = {
    "postgresql+asyncpg": DatabaseDialect.POSTGRESQL,
    "oracle+oracledb": DatabaseDialect.ORACLE,
}
"""Closed DSN scheme vocabulary. Bare schemes refuse: the driver must be explicit."""

_SWEEP_GRANT_TTL_HOURS = 24
"""Sweep grant lifespan. The submit-time db.read grant lapses on its own; the
DB user's own privileges stay the outer boundary while it lives."""


async def _probe_database_dsn(
    dsn: SecretStr, dialect: str, *, probe: str = "credential-intake"
) -> None:
    """Prove a candidate DSN answers SELECT 1. Raises DatabaseCredentialError."""
    source = DatasourceRef(
        datasource_id="credential-intake",
        dialect=DatabaseDialect(dialect),
        dsn=dsn,
    )
    result = await run_database_probe(probe, source, _DB_INTAKE_PROBE_TIMEOUT_S)
    if result.status is ProbeStatus.PASS:
        return
    if result.status is ProbeStatus.TIMEOUT:
        raise DatabaseCredentialError("timeout")
    if result.detail in ("refused", "auth_failed"):
        raise DatabaseCredentialError("refused")
    raise DatabaseCredentialError("unavailable")


def require_db_probe(request: Request) -> DatabaseProber:
    """Live database prober. Tests override via app state; default dials for real."""
    probe: DatabaseProber | None = getattr(request.app.state, "db_probe", None)
    if probe is None:
        return _probe_database_dsn
    return probe


def _database_dialect_from_dsn(dsn: str) -> DatabaseDialect:
    """Closed DSN scheme parse. Unknown schemes refuse with a named error."""
    scheme = dsn.split("://", 1)[0].strip().lower() if "://" in dsn else ""
    try:
        return _DSN_DIALECTS[scheme]
    except KeyError:
        raise HTTPException(
            status_code=400,
            detail="unsupported database scheme: want postgresql+asyncpg or oracle+oracledb",
        ) from None


async def _may_use_tenant(request: Request, operator_id: str, tenant_id: str, admin: bool) -> None:
    """Tenant data-plane gate. Root passes outright; members need a live grant.

    Admin acts additionally require the admin role in that tenant — admin
    power never crosses tenants, and the actor is bound to the session.
    """
    session = await require_operator(request, operator_id)
    if session.is_root:
        return
    services = require_operator_services(request)
    rows = await services.memberships.list_for_user(session.user_id)
    for row in rows:
        if (
            row.revoked_at is None
            and row.tenant_id == tenant_id
            and (not admin or row.is_admin is MembershipRole.ADMIN)
        ):
            return
    raise OperatorAccessError(AccessReason.NOT_A_MEMBER)


async def _may_administer(request: Request, operator_id: str, target_uid: str) -> None:
    """Admin-or-root gate for credential and cutover acts on one user.

    Root sessions pass outright. Anyone else needs a live admin membership
    in a tenant where the target holds a live membership — admin power never
    crosses tenants, and the actor is bound to the session in every case.
    """
    session = await require_operator(request, operator_id)
    if session.is_root:
        return
    require_actor(request, session.user_id)
    services = require_operator_services(request)
    target_rows = await services.memberships.list_for_user(target_uid)
    target_tenants = {row.tenant_id for row in target_rows if row.revoked_at is None}
    granter_rows = await services.memberships.list_for_user(session.user_id)
    for row in granter_rows:
        if (
            row.revoked_at is None
            and row.is_admin is MembershipRole.ADMIN
            and row.tenant_id in target_tenants
        ):
            return
    raise OperatorAccessError(AccessReason.NOT_A_MEMBER)


@router.post(
    "/{operator_id}/tenants/{tenant_id}/credentials",
    response_model=CredentialSummary,
    status_code=201,
)
@traced("edge.operator.credential.submit")
@timed("edge.operator.credential.submit")
async def submit_credential(
    request: Request, operator_id: str, tenant_id: str, body: SubmitCredentialBody
) -> CredentialSummary:
    """Store one provider token. Verified before storage; secret never echoes."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="credential name must be non-blank")
    if not body.token.strip():
        raise HTTPException(status_code=400, detail="credential token must be non-blank")
    if body.provider == "db":
        return await _submit_database_credential(request, tenant_id, name, body.token.strip())
    try:
        scopes = await receive_token(
            tenant_id,
            name,
            SecretStr(body.token.strip()),
            services.credentials,
            require_github_client(request),
        )
    except GitHubError as exc:
        raise HTTPException(status_code=400, detail="github rejected the token") from exc
    logger.info("operator credential stored tenant_id=%s name=%s", tenant_id, name)
    return CredentialSummary(name=name, provider="github", scopes=list(scopes))


async def _submit_database_credential(
    request: Request, tenant_id: str, name: str, dsn: str
) -> CredentialSummary:
    """Probe a database DSN with SELECT 1, then route it to the Bao backend."""
    services = require_operator_services(request)
    dialect = _database_dialect_from_dsn(dsn)
    try:
        await receive_database_credential(
            tenant_id,
            name,
            SecretStr(dsn),
            dialect.value,
            services.credentials,
            require_db_probe(request),
        )
    except DatabaseBackendMissingError as exc:
        raise HTTPException(
            status_code=503, detail="database credential backend not configured"
        ) from exc
    except DatabaseCredentialError as exc:
        _raise_probe_failure(exc)
    logger.info("operator credential stored tenant_id=%s name=%s", tenant_id, name)
    return CredentialSummary(name=name, provider="db", scopes=[])


def _raise_probe_failure(exc: DatabaseCredentialError) -> None:
    """Map a typed probe failure to its HTTP shape. Shared by submit and verify."""
    if exc.reason == "refused":
        raise HTTPException(status_code=400, detail="database rejected the credential") from exc
    if exc.reason == "timeout":
        raise HTTPException(status_code=504, detail="database probe timed out") from exc
    raise HTTPException(status_code=502, detail="database unreachable") from exc


@router.get(
    "/{operator_id}/tenants/{tenant_id}/credentials",
    response_model=list[CredentialSummary],
)
@traced("edge.operator.credential.list")
@timed("edge.operator.credential.list")
async def list_credentials(
    request: Request, operator_id: str, tenant_id: str
) -> list[CredentialSummary]:
    """List stored credential descriptors. Secret material never listed."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    rows = await services.credentials.list_summaries(tenant_id)
    return [
        CredentialSummary(name=row.name, provider=row.provider, scopes=list(row.scopes))
        for row in rows
    ]


@router.delete("/{operator_id}/tenants/{tenant_id}/credentials/{name}")
@traced("edge.operator.credential.revoke")
@timed("edge.operator.credential.revoke")
async def revoke_credential(
    request: Request, operator_id: str, tenant_id: str, name: str
) -> dict[str, bool]:
    """Revoke one stored token. Idempotent; absent rows report revoked=false."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    revoked = await services.credentials.revoke(tenant_id, name)
    logger.info("operator credential revoked tenant_id=%s name=%s", tenant_id, name)
    return {"revoked": revoked}


@router.post(
    "/{operator_id}/tenants/{tenant_id}/inventory",
    response_model=InventoryResult,
)
@traced("edge.operator.inventory.capture")
@timed("edge.operator.inventory.capture")
async def capture_inventory(
    request: Request, operator_id: str, tenant_id: str, body: CaptureInventoryBody
) -> InventoryResult:
    """Enumerate what a stored credential can see. Stateless; nothing stored."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, body.credential)
    if plaintext is None:
        raise HTTPException(status_code=404, detail=f"unknown credential: {body.credential}")
    token = SecretStr(plaintext.decode("utf-8", errors="replace"))
    client = require_github_client(request)
    try:
        orgs, orgs_truncated = await client.list_orgs(token)
    except GitHubError as exc:
        if str(exc) == "github rejected the token":
            raise HTTPException(status_code=400, detail="stored token is no longer valid") from exc
        raise HTTPException(status_code=502, detail="github enumeration failed") from exc
    rows: list[InventoryOrg] = []
    truncated = orgs_truncated
    for org in orgs:
        try:
            repos, repos_truncated = await client.list_repos(token, org.login)
        except GitHubError:
            repos, repos_truncated = (), True
        truncated = truncated or repos_truncated
        rows.append(
            InventoryOrg(
                login=org.login,
                repos=[
                    InventoryRepo(
                        full_name=repo.full_name,
                        remote_id=repo.remote_id,
                        default_branch=repo.default_branch,
                        private=repo.private,
                    )
                    for repo in repos
                ],
                truncated=repos_truncated,
            )
        )
    logger.info(
        "provider inventory captured tenant_id=%s orgs=%d truncated=%s",
        tenant_id,
        len(rows),
        truncated,
    )
    return InventoryResult(orgs=rows, truncated=truncated)


@router.patch(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}",
    response_model=ApplicationSaveResult,
)
@traced("edge.operator.application.patch")
@timed("edge.operator.application.patch")
async def patch_application(
    request: Request, operator_id: str, tenant_id: str, name: str, body: PatchApplicationBody
) -> ApplicationSaveResult:
    """Update one application's content. Name and tenant never change.

    Disclaimed orgs drop their snapshots; current orgs enumerate inline.
    Enumeration is best effort per org and never fails the save.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.applications.get(tenant_id, name)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    if body.status is not None and body.status not in _APPLICATION_STATUSES:
        raise HTTPException(status_code=400, detail=f"unknown status: {body.status}")
    if body.credential is not None:
        await _check_credential(services, tenant_id, body.credential.strip())
    orgs = None if body.orgs is None else _normalize_orgs(body.orgs)
    updated = await services.applications.put(
        stored.model_copy(
            update={
                field: value
                for field, value in {
                    "repos": None if body.repos is None else tuple(body.repos),
                    "services": None if body.services is None else tuple(body.services),
                    "systems": None if body.systems is None else tuple(body.systems),
                    "owner_team": body.owner_team,
                    "contact": body.contact,
                    "credential": None if body.credential is None else body.credential.strip(),
                    "orgs": orgs,
                    "status": body.status,
                }.items()
                if value is not None
            }
        )
    )
    if orgs is not None:
        for disclaimed in set(stored.orgs) - set(orgs):
            await services.candidates.delete_for_org(tenant_id, name, disclaimed)
    logger.info("operator application updated tenant_id=%s name=%s", tenant_id, name)
    enumerated = [
        await _enumerate_org_inline(
            services,
            require_github_client(request),
            tenant_id,
            name,
            org,
            updated.credential,
        )
        for org in updated.orgs
    ]
    return ApplicationSaveResult(**updated.model_dump(), enumerated=enumerated)


@router.delete("/{operator_id}/tenants/{tenant_id}/applications/{name}")
@traced("edge.operator.application.delete")
@timed("edge.operator.application.delete")
async def delete_application(
    request: Request, operator_id: str, tenant_id: str, name: str
) -> dict[str, bool]:
    """Delete one application profile. Idempotent; absent rows report deleted=false.

    Registry rows are evidence and stay: deleting a profile removes the
    living header only, never captured repos.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    deleted = await services.applications.delete(tenant_id, name)
    logger.info("operator application deleted tenant_id=%s name=%s", tenant_id, name)
    return {"deleted": deleted}


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/orgs/{org}/enumerate",
    response_model=OrgEnumerateReport,
)
@traced("edge.operator.candidate.enumerate")
@timed("edge.operator.candidate.enumerate")
async def enumerate_org(
    request: Request, operator_id: str, tenant_id: str, name: str, org: str
) -> OrgEnumerateReport:
    """Snapshot one claimed org's repos into candidates. Refresh is explicit."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await services.applications.get(tenant_id, name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    login = _normalize_org(org)
    if not login:
        raise HTTPException(status_code=400, detail=f"org names one provider login: {org}")
    report = await _enumerate_org_inline(
        services,
        require_github_client(request),
        tenant_id,
        name,
        login,
        profile.credential,
    )
    if report.error:
        raise HTTPException(status_code=400, detail=report.error)
    return report


@router.get(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/candidates",
    response_model=list[CandidateRead],
)
@traced("edge.operator.candidate.list")
@timed("edge.operator.candidate.list")
async def list_candidates(
    request: Request, operator_id: str, tenant_id: str, name: str
) -> list[CandidateRead]:
    """All candidates for one profile. Members read; ordered org then repo."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await services.applications.get(tenant_id, name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    return [
        CandidateRead(**row.model_dump())
        for row in await services.candidates.list_for_profile(tenant_id, name)
    ]


@router.patch(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/candidates/select",
)
@traced("edge.operator.candidate.select")
@timed("edge.operator.candidate.select")
async def select_candidates(
    request: Request,
    operator_id: str,
    tenant_id: str,
    name: str,
    body: SelectCandidatesBody,
) -> dict[str, int]:
    """Flip the admin's selection. Explicit roots, one org, or everything."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await services.applications.get(tenant_id, name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    org = None
    if body.org is not None:
        org = _normalize_org(body.org)
        if not org:
            raise HTTPException(status_code=400, detail=f"org names one provider login: {body.org}")
    roots: tuple[str, ...] | None = None
    if body.repo_roots is not None:
        roots = tuple(
            dict.fromkeys(
                root for root in (_canonical_root(str(entry)) for entry in body.repo_roots) if root
            )
        )
    changed = await services.candidates.set_selected(tenant_id, name, roots, org, body.value)
    logger.info(
        "candidates selection set tenant_id=%s name=%s value=%s changed=%d",
        tenant_id,
        name,
        body.value,
        changed,
    )
    return {"changed": changed}


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/process",
    response_model=OrgRunStatus,
    status_code=202,
)
@traced("edge.operator.candidate.process")
@timed("edge.operator.candidate.process")
async def process_candidates(
    request: Request,
    operator_id: str,
    tenant_id: str,
    name: str,
    body: ProcessBody,
) -> OrgRunStatus:
    """Chain clone then record over claimed candidates. Selection runs.

    Empty roots means all selected rows; explicit roots must be selected.
    A dead token refuses before anything queues; the UI polls the run.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await services.applications.get(tenant_id, name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    if not profile.credential:
        raise HTTPException(status_code=400, detail="profile has no credential stored")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, profile.credential)
    if plaintext is None:
        raise HTTPException(status_code=400, detail=f"unknown credential: {profile.credential}")
    token = SecretStr(plaintext.decode("utf-8", errors="replace"))
    try:
        await require_github_client(request).verify_token(token)
    except GitHubError as exc:
        raise HTTPException(status_code=400, detail="stored token is no longer valid") from exc
    roots: tuple[str, ...] | None = None
    if body.repo_roots is not None:
        roots = tuple(
            dict.fromkeys(
                root for root in (_canonical_root(str(entry)) for entry in body.repo_roots) if root
            )
        )
    claimed = await services.candidates.claim_for_run(tenant_id, name, roots)
    if not claimed:
        raise HTTPException(status_code=400, detail="nothing selected to process")
    orgs = sorted({row.org for row in claimed})
    run = start_run_record(
        tenant_id, name, orgs[0] if len(orgs) == 1 else "", profile.credential, operator_id
    )
    known: dict[str, list[str]] = {}
    for catalog_row in await services.datasources.list_for_tenant(tenant_id):
        known.setdefault(catalog_row.datasource_id, list(catalog_row.schemas))
    for entry in profile.systems:
        try:
            binding = decode_binding(entry)
        except ValueError:
            continue
        known.setdefault(binding.datasource_id, list(binding.schemas))

    async def _supervised() -> None:
        try:
            await run_selected_capture(
                run=run,
                roots=claimed,
                token=token,
                clone=require_clone_port(request),
                registry=services.registry,
                candidates=services.candidates,
                applications=services.applications,
                known_datasources=known,
                catalog=services.datasources,
            )
        except asyncio.CancelledError:
            run.state = "refused"
            run.detail = "run task cancelled before completion"
            logger.warning(
                "selected capture cancelled tenant_id=%s name=%s run_id=%s",
                tenant_id,
                name,
                run.run_id,
                exc_info=True,
            )
            raise
        except Exception:
            run.state = "refused"
            run.detail = "run task failed unexpectedly"
            logger.exception("selected capture task failed tenant_id=%s name=%s", tenant_id, name)

    task = asyncio.create_task(_supervised())
    task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
    logger.info(
        "selected capture started tenant_id=%s name=%s run_id=%s claimed=%d",
        tenant_id,
        name,
        run.run_id,
        len(claimed),
    )
    return await _run_status(services, run)


def _datasource_read(row: TenantDatasource) -> TenantDatasourceRead:
    """One shared definition plus its latest sweep handle. Idle when never swept."""
    run = sweep_summary_for(row.tenant_id, row.datasource_id)
    if run is None:
        sweep = SweepState(state="idle")
    else:
        sweep = SweepState(
            state=run.state,
            run_id=run.run_id,
            progress=SweepProgress(done=run.tables_swept, total=run.tables_swept),
            failed_tables=run.failed_tables,
            complete=run.complete,
            truncated=run.truncated,
            updated_at=run.updated_at.isoformat(),
        )
    return TenantDatasourceRead(**row.model_dump(), sweep_state=sweep)


@router.get(
    "/{operator_id}/tenants/{tenant_id}/datasources",
    response_model=list[TenantDatasourceRead],
)
@traced("edge.operator.datasource.list")
@timed("edge.operator.datasource.list")
async def list_tenant_datasources(
    request: Request, operator_id: str, tenant_id: str
) -> list[TenantDatasourceRead]:
    """Shared datasource definitions. Members read; admins manage."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    return [_datasource_read(row) for row in await services.datasources.list_for_tenant(tenant_id)]


@router.get(
    "/{operator_id}/tenants/{tenant_id}/datasources/signals",
    response_model=DatasourceSignalsReport,
)
@traced("edge.operator.datasource.signals")
@timed("edge.operator.datasource.signals")
async def datasource_signals(
    request: Request, operator_id: str, tenant_id: str
) -> DatasourceSignalsReport:
    """Live liveness per datasource for the operator display. Members read.

    The same shared reader the agent loop consumes, over the same knowledge
    base — the display and the consult order cannot disagree. Absent rows
    read unsigned; an unwired reader degrades to empty with a loud log.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    reader = require_services(request).datasource_signals
    if reader is None:
        logger.warning(
            "datasource signals unread tenant_id=%s reason=%s",
            tenant_id,
            "no-datasource-signals-reader",
        )
        return DatasourceSignalsReport(tenant_id=tenant_id, signals=[])
    known = await reader.signals_for_tenant(tenant_id)
    rows = []
    for datasource_id, signals in sorted(known.items()):
        reasons = []
        if signals.verified:
            reasons.append("verified")
        if signals.hot:
            reasons.append("hot")
        rows.append(
            DatasourceSignalRead(
                datasource_id=datasource_id,
                verified=signals.verified,
                hot=signals.hot,
                reasons=reasons,
            )
        )
    logger.info("tenant datasource signals read tenant_id=%s datasources=%d", tenant_id, len(rows))
    return DatasourceSignalsReport(tenant_id=tenant_id, signals=rows)


@router.post(
    "/{operator_id}/tenants/{tenant_id}/datasources",
    response_model=TenantDatasourceRead,
    status_code=201,
)
@traced("edge.operator.datasource.create")
@timed("edge.operator.datasource.create")
async def create_tenant_datasource(
    request: Request,
    operator_id: str,
    tenant_id: str,
    body: TenantDatasourceBody,
) -> TenantDatasourceRead:
    """Define one shared datasource. Secrets stay in the credential store."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    datasource_id = (body.datasource_id or "").strip()
    if not datasource_id:
        raise HTTPException(status_code=400, detail="datasource needs a non-blank id")
    dialect = _datasource_dialect(body.dialect or "postgresql")
    credential = (body.credential or "").strip()
    await _check_credential(services, tenant_id, credential)
    stored = await services.datasources.put(
        TenantDatasource(
            tenant_id=tenant_id,
            datasource_id=datasource_id,
            dialect=dialect.value,
            credential=credential,
            host=(body.host or "").strip(),
            port=(body.port or "").strip(),
            database=(body.database or "").strip(),
            tcps=bool(body.tcps),
            schemas=tuple(sorted({item.strip() for item in (body.schemas or []) if item.strip()})),
            tables=tuple(sorted({item.strip() for item in (body.tables or []) if item.strip()})),
            verified=False,
            stats_polling_disabled=body.stats_polling_disabled or False,
        )
    )
    logger.info(
        "tenant datasource defined tenant_id=%s datasource_id=%s",
        tenant_id,
        datasource_id,
    )
    return _datasource_read(stored)


@router.get(
    "/{operator_id}/tenants/{tenant_id}/datasources/{datasource_id}",
    response_model=TenantDatasourceRead,
)
@traced("edge.operator.datasource.get")
@timed("edge.operator.datasource.get")
async def get_tenant_datasource(
    request: Request, operator_id: str, tenant_id: str, datasource_id: str
) -> TenantDatasourceRead:
    """One shared datasource definition. Members read."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.datasources.get(tenant_id, datasource_id.strip())
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown datasource: {datasource_id}")
    return _datasource_read(stored)


@router.get(
    "/{operator_id}/tenants/{tenant_id}/datasources/{datasource_id}/connection",
    response_model=TenantDatasourceConnectionRead,
)
@traced("edge.operator.datasource.connection")
@timed("edge.operator.datasource.connection")
async def get_tenant_datasource_connection(
    request: Request, operator_id: str, tenant_id: str, datasource_id: str
) -> TenantDatasourceConnectionRead:
    """Non-secret connection metadata for the Edit form. Members read.

    Host, port, and database/service name are operator-visible by decision.
    Username and password never leave the credential store.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.datasources.get(tenant_id, datasource_id.strip())
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown datasource: {datasource_id}")
    if not stored.credential:
        raise HTTPException(status_code=400, detail="datasource has no credential stored")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, stored.credential)
    if plaintext is None:
        raise HTTPException(status_code=404, detail=f"unknown credential: {stored.credential}")
    metadata = resolve_connection(stored, plaintext)
    if metadata is None:
        raise HTTPException(status_code=422, detail="stored connection string is unreadable")
    host, port, database, tcps = metadata
    logger.info(
        "tenant datasource connection read tenant_id=%s datasource_id=%s",
        tenant_id,
        datasource_id,
    )
    return TenantDatasourceConnectionRead(host=host, port=port, database=database, tcps=tcps)


@router.patch(
    "/{operator_id}/tenants/{tenant_id}/datasources/{datasource_id}",
    response_model=TenantDatasourceRead,
)
@traced("edge.operator.datasource.patch")
@timed("edge.operator.datasource.patch")
async def patch_tenant_datasource(
    request: Request,
    operator_id: str,
    tenant_id: str,
    datasource_id: str,
    body: TenantDatasourceBody,
) -> TenantDatasourceRead:
    """Update one shared datasource. The id comes from the URL; any body id is ignored.

    Any change un-verifies: re-probe after edit.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.datasources.get(tenant_id, datasource_id.strip())
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown datasource: {datasource_id}")
    if body.credential is not None:
        await _check_credential(services, tenant_id, body.credential.strip())
    updated = await services.datasources.put(
        stored.model_copy(
            update={
                field: value
                for field, value in {
                    "dialect": (
                        None if body.dialect is None else _datasource_dialect(body.dialect).value
                    ),
                    "credential": (None if body.credential is None else body.credential.strip()),
                    "host": None if body.host is None else body.host.strip(),
                    "port": None if body.port is None else body.port.strip(),
                    "database": None if body.database is None else body.database.strip(),
                    "tcps": body.tcps,
                    "schemas": (
                        None
                        if body.schemas is None
                        else tuple(sorted({item.strip() for item in body.schemas if item.strip()}))
                    ),
                    "tables": (
                        None
                        if body.tables is None
                        else tuple(sorted({item.strip() for item in body.tables if item.strip()}))
                    ),
                    "verified": False,
                    "stats_polling_disabled": body.stats_polling_disabled,
                }.items()
                if value is not None
            }
        )
    )
    cancel_sweep(tenant_id, stored.datasource_id)
    logger.info(
        "tenant datasource updated tenant_id=%s datasource_id=%s",
        tenant_id,
        datasource_id,
    )
    return _datasource_read(updated)


@router.delete("/{operator_id}/tenants/{tenant_id}/datasources/{datasource_id}")
@traced("edge.operator.datasource.delete")
@timed("edge.operator.datasource.delete")
async def delete_tenant_datasource(
    request: Request, operator_id: str, tenant_id: str, datasource_id: str
) -> dict[str, bool]:
    """Delete one shared datasource. Idempotent; repos keep their last claim."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    deleted = await services.datasources.delete(tenant_id, datasource_id.strip())
    cancel_sweep(tenant_id, datasource_id.strip())
    logger.info(
        "tenant datasource deleted tenant_id=%s datasource_id=%s",
        tenant_id,
        datasource_id,
    )
    if deleted:
        # Definition first, runtime rows second: the definition is the source
        # of truth while the read-model teardown rides a second chain.
        # A failed cascade logs loud and heals via the poller reconcile plus
        # the stats TTL; it never fails the delete.
        try:
            eraser = require_services(request).erasure
            if eraser is not None:
                removed = await eraser.aerase(tenant_id, datasource_id.strip())
                logger.info(
                    "tenant datasource erased tenant_id=%s datasource_id=%s removed=%s",
                    tenant_id,
                    datasource_id,
                    removed,
                )
            else:
                logger.warning(
                    "tenant datasource erasure skipped tenant_id=%s datasource_id=%s reason=%s",
                    tenant_id,
                    datasource_id,
                    "no-erasure-publisher",
                )
        except Exception:
            logger.exception(
                "tenant datasource erasure failed tenant_id=%s datasource_id=%s",
                tenant_id,
                datasource_id,
            )
    return {"deleted": deleted}


@router.post(
    "/{operator_id}/tenants/{tenant_id}/datasources/verify",
    response_model=TenantDatasourceRead,
)
@traced("edge.operator.datasource.verify")
@timed("edge.operator.datasource.verify")
async def verify_tenant_datasource(
    request: Request,
    operator_id: str,
    tenant_id: str,
    body: VerifyTenantDatasourceBody,
) -> TenantDatasourceRead:
    """Prove one shared datasource with a bounded live probe. Flips verified.

    A test connection opens a direct, throwaway connection: no pooled
    checkout, no snapshot read or write. Only a PASS flips the flag. The
    estate sweep is a separate submit: POST the sweep route to start
    reflection and poll its run key. A failed sweep never un-verifies the
    proven connection.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.datasources.get(tenant_id, body.datasource_id.strip())
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown datasource: {body.datasource_id}")
    if not stored.credential:
        raise HTTPException(status_code=400, detail="datasource has no credential to probe with")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, stored.credential)
    if plaintext is None:
        raise HTTPException(status_code=404, detail=f"unknown credential: {stored.credential}")
    resolved = resolve_dsn(stored, plaintext)
    if resolved is None:
        raise HTTPException(
            status_code=400,
            detail="datasource endpoint needs a host and a credential login",
        )
    dsn = SecretStr(resolved.decode("utf-8", errors="replace"))
    try:
        await require_db_probe(request)(
            dsn,
            stored.dialect,
            probe="datasource-verify",
        )
    except DatabaseCredentialError as exc:
        _raise_probe_failure(exc)
    verified = await services.datasources.set_verified(tenant_id, stored.datasource_id, True)
    assert verified is not None
    # Flag first, signals second: the definition row stays the source of truth
    # while the read-model upsert rides a separate chain. A failed upsert logs
    # loud and heals on the next poll tick; it never fails the verify.
    try:
        publisher = require_services(request).signals
        if publisher is not None:
            await publisher.amark_verified(tenant_id, stored.datasource_id, True, datetime.now(UTC))
        else:
            logger.warning(
                "verify signals unwritten tenant_id=%s datasource_id=%s reason=%s",
                tenant_id,
                stored.datasource_id,
                "no-signals-publisher",
            )
    except Exception:
        logger.exception(
            "verify signals unwritten tenant_id=%s datasource_id=%s",
            tenant_id,
            stored.datasource_id,
        )
    logger.info(
        "tenant datasource verified tenant_id=%s datasource_id=%s",
        tenant_id,
        stored.datasource_id,
    )
    return _datasource_read(verified)


def _sweep_read(run: DatasourceSweepRun) -> SweepRunRead:
    """One sweep run for polling. Progress is done/total of swept tables."""
    return SweepRunRead(
        run_id=run.run_id,
        tenant_id=run.tenant_id,
        datasource_id=run.datasource_id,
        state=run.state,
        detail=run.detail,
        progress=SweepProgress(done=run.tables_swept, total=run.tables_swept),
        failed_tables=run.failed_tables,
        complete=run.complete,
        truncated=run.truncated,
        updated_at=run.updated_at.isoformat(),
    )


@router.post(
    "/{operator_id}/tenants/{tenant_id}/datasources/{datasource_id}/sweep",
    response_model=SweepRunRead,
    status_code=202,
)
@traced("edge.operator.datasource.sweep.submit")
@timed("edge.operator.datasource.sweep.submit")
async def sweep_tenant_datasource(
    request: Request,
    operator_id: str,
    tenant_id: str,
    datasource_id: str,
    retry_failures: bool = False,
) -> SweepRunRead:
    """Submit one estate sweep. Returns the run key at once; poll it for changes.

    Verify first: an unverified datasource refuses here instead of burning a
    full-estate reflection against a dead credential. Single-flight per
    datasource — resubmitting while one runs returns the existing run key.

    With retry_failures, only the ledger's unresolved keys are reflected;
    anything else 400s when there is nothing to retry. The retry scope is
    system-derived from persisted failures, never operator-supplied.

    The sweep reads only the approved schemas: one approved schema becomes
    the capture namespace, so reflection never leaves it. Several approved
    schemas cannot ride one capture, so that case stays unscoped and logs
    loud. Submitting also issues the time-boxed db.read grant the capture
    gate checks — a real grant for the datasource, lapsing after a day —
    instead of failing closed on no_match. Rows with no approved scope get
    no grant; the gate decides those as before.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.datasources.get(tenant_id, datasource_id.strip())
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown datasource: {datasource_id}")
    if not stored.verified:
        raise HTTPException(
            status_code=400, detail=f"datasource not verified: {stored.datasource_id}"
        )
    if not stored.credential:
        raise HTTPException(status_code=400, detail="datasource has no credential to sweep with")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, stored.credential)
    if plaintext is None:
        raise HTTPException(status_code=404, detail=f"unknown credential: {stored.credential}")
    resolved = resolve_dsn(stored, plaintext)
    if resolved is None:
        raise HTTPException(
            status_code=400,
            detail="datasource endpoint needs a host and a credential login",
        )
    dsn = SecretStr(resolved.decode("utf-8", errors="replace"))
    catalog = require_services(request).catalog
    scope_schemas = tuple(stored.schemas)
    namespace: str | None = None
    if len(scope_schemas) == 1:
        namespace = scope_schemas[0]
    elif len(scope_schemas) > 1:
        logger.warning(
            "sweep scope has several schemas tenant_id=%s datasource_id=%s "
            "schemas=%d; one capture takes one namespace, so reflection stays unscoped",
            tenant_id,
            stored.datasource_id,
            len(scope_schemas),
        )
    grants_port = require_services(request).grants
    if grants_port is not None and scope_schemas:
        grants_port.issue(
            Grant(
                tenant_id=tenant_id,
                capability="db.read",
                datasource_id=stored.datasource_id,
                resource="*",
                valid_until=datetime.now(UTC) + timedelta(hours=_SWEEP_GRANT_TTL_HOURS),
            )
        )
        logger.info(
            "sweep grant issued tenant_id=%s datasource_id=%s scope_schemas=%d",
            tenant_id,
            stored.datasource_id,
            len(scope_schemas),
        )
    retry_keys: tuple[str, ...] | None = None
    if retry_failures:
        failure_store = require_services(request).failures
        unresolved = (
            await failure_store.unresolved_for(tenant_id, stored.datasource_id)
            if failure_store is not None
            else ()
        )
        if not unresolved:
            raise HTTPException(
                status_code=400,
                detail=f"no unresolved failures to retry: {stored.datasource_id}",
            )
        retry_keys = tuple(failure.qualified_key for failure in unresolved)
        logger.info(
            "tenant datasource sweep retrying tenant_id=%s datasource_id=%s keys=%d",
            tenant_id,
            stored.datasource_id,
            len(retry_keys),
        )
    sweep_request = DatabaseCatalogRequest(
        tenant_id=tenant_id,
        source=DatasourceRef(
            datasource_id=stored.datasource_id,
            dialect=DatabaseDialect(stored.dialect),
            namespace=namespace,
            dsn=dsn,
        ),
        force_refresh=True,
        include_counts=True,
        retry_keys=retry_keys,
    )
    sweep_key = configuration_key(sweep_request)
    idempotency_key = (request.headers.get("idempotency-key", "") or "").strip()
    if idempotency_key and services.sweep_runs is not None:
        replay = await services.sweep_runs.find_by_idempotency(
            tenant_id, stored.datasource_id, idempotency_key
        )
        if replay is not None:
            logger.info(
                "tenant datasource sweep replayed tenant_id=%s datasource_id=%s run_id=%s",
                tenant_id,
                stored.datasource_id,
                replay.run_id,
            )
            existing = get_sweep_run(replay.run_id)
            if existing is not None:
                return _sweep_read(existing)
            return SweepRunRead(
                run_id=replay.run_id,
                tenant_id=replay.tenant_id,
                datasource_id=replay.datasource_id,
                state=replay.state,  # type: ignore[arg-type]
                detail=replay.detail,
                progress=SweepProgress(done=replay.tables_swept, total=replay.tables_swept),
                failed_tables=replay.failed_tables,
                complete=replay.complete,
                truncated=replay.truncated,
                updated_at=datetime.now(UTC).isoformat(),
            )
    run, fresh = start_sweep_record(tenant_id, stored.datasource_id, sweep_key)
    sweep_request = sweep_request.model_copy(update={"run_id": run.run_id})
    if services.sweep_runs is not None:
        from inquest.operator.run_records import SweepRunRecord

        await services.sweep_runs.put(
            SweepRunRecord(
                tenant_id=run.tenant_id,
                datasource_id=run.datasource_id,
                run_id=run.run_id,
                configuration_key=run.configuration_key,
                state=run.state,
                detail=run.detail,
                owners_done=run.owners_done,
                owners_total=run.owners_total,
                tables_swept=run.tables_swept,
                tables_refused=run.tables_refused,
                failed_tables=run.failed_tables,
                complete=run.complete,
                truncated=run.truncated,
                idempotency_key=idempotency_key,
            )
        )

    async def _supervised() -> None:
        try:
            await run_datasource_sweep(run=run, catalog=catalog, request=sweep_request)
        except Exception:
            logger.exception(
                "datasource sweep task failed tenant_id=%s datasource_id=%s run_id=%s",
                tenant_id,
                stored.datasource_id,
                run.run_id,
            )
        if services.sweep_runs is not None:
            from inquest.operator.run_records import SweepRunRecord

            await services.sweep_runs.put(
                SweepRunRecord(
                    tenant_id=run.tenant_id,
                    datasource_id=run.datasource_id,
                    run_id=run.run_id,
                    configuration_key=run.configuration_key,
                    state=run.state,
                    detail=run.detail,
                    owners_done=run.owners_done,
                    owners_total=run.owners_total,
                    tables_swept=run.tables_swept,
                    tables_refused=run.tables_refused,
                    failed_tables=run.failed_tables,
                    complete=run.complete,
                    truncated=run.truncated,
                    idempotency_key=idempotency_key,
                )
            )

    if fresh:
        task = asyncio.create_task(_supervised())
        register_sweep_task(run.run_id, task)
        task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
    logger.info(
        "tenant datasource sweep submitted tenant_id=%s datasource_id=%s run_id=%s fresh=%s",
        tenant_id,
        stored.datasource_id,
        run.run_id,
        fresh,
    )
    return _sweep_read(run)


def _require_poller_deps(request: Request) -> PollerDeps:
    """Sample-now wiring. 503 when the app variant omits the poller bundle."""
    deps: PollerDeps | None = getattr(request.app.state, "poller_deps", None)
    if not isinstance(deps, PollerDeps):
        raise HTTPException(status_code=503, detail="sample-now not configured")
    return deps


@router.post(
    "/{operator_id}/tenants/{tenant_id}/datasources/{datasource_id}/sample",
    response_model=SampleResult,
)
@traced("edge.operator.datasource.sample")
@timed("edge.operator.datasource.sample")
async def sample_tenant_datasource(
    request: Request, operator_id: str, tenant_id: str, datasource_id: str
) -> SampleResult:
    """Sample one datasource on demand. Admins only; the poller's own read.

    Reuses the poll tick's sample_target outright over the serve-wired
    stores: same per-table timeouts, same count budget, no second path.
    The closed decision rides verbatim: sampled, skipped:<reason>, or
    failed:<reason>. Only a PASS-free auth death un-verifies; timeouts and
    faults never flip the flag.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.datasources.get(tenant_id, datasource_id.strip())
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown datasource: {datasource_id}")
    if not stored.credential:
        raise HTTPException(status_code=400, detail="datasource has no credential to sample with")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, stored.credential)
    if plaintext is None:
        raise HTTPException(status_code=404, detail=f"unknown credential: {stored.credential}")
    resolved = resolve_dsn(stored, plaintext)
    if resolved is None:
        raise HTTPException(
            status_code=400,
            detail="datasource endpoint needs a host and a credential login",
        )
    target = PollTarget(
        tenant_id=tenant_id,
        datasource_id=stored.datasource_id,
        source=DatasourceRef(
            datasource_id=stored.datasource_id,
            dialect=DatabaseDialect(stored.dialect),
            dsn=SecretStr(resolved.decode("utf-8", errors="replace")),
        ),
    )
    result = await sample_target(_require_poller_deps(request), target, datetime.now(UTC))
    logger.info(
        "tenant datasource sampled tenant_id=%s datasource_id=%s decision=%s samples=%d",
        tenant_id,
        stored.datasource_id,
        result.decision,
        result.samples,
    )
    return SampleResult(
        tenant_id=result.tenant_id,
        datasource_id=result.datasource_id,
        decision=result.decision,
        samples=result.samples,
    )


@router.get(
    "/{operator_id}/tenants/{tenant_id}/datasources/sweeps/{run_id}",
    response_model=SweepRunRead,
)
@traced("edge.operator.datasource.sweep.status")
@timed("edge.operator.datasource.sweep.status")
async def datasource_sweep_status(
    request: Request, operator_id: str, tenant_id: str, run_id: str
) -> SweepRunRead:
    """Polled sweep state. Members read; foreign or unknown runs 404.

    Falls back to the durable row when the in-memory handle is gone
    after a restart, so polling survives the process boundary.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    run = get_sweep_run(run_id.strip())
    if run is not None and run.tenant_id == tenant_id:
        tenant = await services.tenants.get(tenant_id)
        if tenant is None or tenant.operator_id != operator_id:
            raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
        return _sweep_read(run)
    if services.sweep_runs is not None:
        stored = await services.sweep_runs.get(run_id.strip())
        if stored is not None and stored.tenant_id == tenant_id:
            tenant = await services.tenants.get(tenant_id)
            if tenant is None or tenant.operator_id != operator_id:
                raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
            return SweepRunRead(
                run_id=stored.run_id,
                tenant_id=stored.tenant_id,
                datasource_id=stored.datasource_id,
                state=stored.state,  # type: ignore[arg-type]
                detail=stored.detail,
                progress=SweepProgress(done=stored.tables_swept, total=stored.tables_swept),
                failed_tables=stored.failed_tables,
                complete=stored.complete,
                truncated=stored.truncated,
                updated_at=datetime.now(UTC).isoformat(),
            )
    raise HTTPException(status_code=404, detail=f"unknown run: {run_id}")


@router.get(
    "/{operator_id}/tenants/{tenant_id}/datasources/{datasource_id}/failures",
    response_model=DatasourceFailuresRead,
)
@traced("edge.operator.datasource.failures")
@timed("edge.operator.datasource.failures")
async def datasource_sweep_failures(
    request: Request,
    operator_id: str,
    tenant_id: str,
    datasource_id: str,
    limit: int = 100,
) -> DatasourceFailuresRead:
    """List persisted per-table failures. Members read; foreign rows 404.

    Bounded: at most `limit` rows (1-500), ordered by key. Empty when the
    ledger is unwired or every failure has resolved.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    stored = await services.datasources.get(tenant_id, datasource_id.strip())
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown datasource: {datasource_id}")
    failure_store = require_services(request).failures
    bounded_limit = max(1, min(limit, 500))
    failures = (
        await failure_store.unresolved_for(tenant_id, stored.datasource_id)
        if failure_store is not None
        else ()
    )
    counts = (
        await failure_store.counts_for(tenant_id, stored.datasource_id)
        if failure_store is not None
        else {}
    )
    logger.info(
        "tenant datasource failures listed tenant_id=%s datasource_id=%s failures=%d",
        tenant_id,
        stored.datasource_id,
        len(failures),
    )
    return DatasourceFailuresRead(
        tenant_id=tenant_id,
        datasource_id=stored.datasource_id,
        counts=counts,
        failures=list(failures[:bounded_limit]),
    )


def _canonical_root(entry: str) -> str:
    """Normalize a repo entry to lowercase org/repo for comparison.

    Accepts full URLs, scp-style remotes, and bare org/repo alike; display
    keeps the typed form, checks use the canonical one. Lowercasing matches
    provider identity (org and repo names are case-insensitive) so case
    variants never fork into two rows, two dirs, or two registry entries.
    """
    root = entry.strip()
    for scheme in ("https://", "http://", "git://", "ssh://"):
        if root.startswith(scheme):
            root = root[len(scheme) :]
            break
    if "@" in root.split("/", 1)[0]:
        root = root.split("@", 1)[1]
    if ":" in root.split("/", 1)[0] and "/" not in root.split(":", 1)[0]:
        host, _, path = root.partition(":")
        if "." in host:
            root = path
    elif "/" in root and "." in root.split("/", 1)[0]:
        root = root.split("/", 1)[1]
    if root.endswith(".git"):
        root = root[: -len(".git")]
    return root.strip("/").lower()


class _MapResolver:
    """Registry-backed resolver. Unknown roots answer None, never raise."""

    def __init__(self, services_by_root: dict[str, tuple[str, ...]]) -> None:
        self._services = services_by_root

    async def repo_services(self, repo_root: str) -> tuple[str, ...] | None:
        """Services a captured repo hosts, or None when never captured."""
        return self._services.get(repo_root)


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/validate",
    response_model=list[Finding],
)
@traced("edge.operator.application.validate")
@timed("edge.operator.application.validate")
async def validate_application_route(
    request: Request, operator_id: str, tenant_id: str, name: str
) -> list[Finding]:
    """Check one profile: expand orgs, resolve repos, report findings.

    org: entries expand live through the profile's credential (dynamic:
    later captures join without editing). Findings never write; the profile
    stores as draft until review.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await services.applications.get(tenant_id, name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    rows = await services.registry.list_for_tenant(tenant_id)
    captured = {row.repo_root: tuple(row.services) for row in rows}
    provisional = {row.repo_root for row in rows if (row.evidence or {}).get("provisional") is True}
    expanded: list[str] = []
    uncaptured: list[str] = []
    findings: list[Finding] = []
    token: SecretStr | None = None
    if profile.credential:
        plaintext = await services.credentials.fetch_plaintext(tenant_id, profile.credential)
        if plaintext is None:
            findings.append(
                Finding(
                    severity="error",
                    code="unknown-credential",
                    detail=f"credential not stored: {profile.credential}",
                )
            )
        else:
            token = SecretStr(plaintext.decode("utf-8", errors="replace"))
    for entry in profile.repos:
        if not entry.startswith("org:"):
            canonical = _canonical_root(entry)
            if not canonical:
                findings.append(
                    Finding(severity="error", code="empty-repo", detail="repo entry names nothing")
                )
                continue
            expanded.append(canonical)
            continue
        login = entry[4:].strip()
        if not login:
            findings.append(
                Finding(severity="error", code="empty-org", detail="org entry names nothing")
            )
            continue
        if token is None:
            findings.append(
                Finding(
                    severity="error",
                    code="org-needs-credential",
                    detail=f"org entry needs the profile credential: {entry}",
                )
            )
            continue
        try:
            members, member_truncated = await require_github_client(request).list_repos(
                token, login
            )
        except GitHubError as exc:
            logger.warning(
                "org expansion failed tenant_id=%s name=%s",
                tenant_id,
                name,
                exc_info=True,
            )
            findings.append(
                Finding(
                    severity="error",
                    code="org-unresolvable",
                    detail=f"org not enumerable: {login} ({exc})",
                )
            )
            continue
        if member_truncated:
            findings.append(
                Finding(
                    severity="warning",
                    code="org-truncated",
                    detail=f"org capped at provider page limit: {login}",
                )
            )
        for member in members:
            canonical_member = member.full_name.strip().lower().strip("/")
            expanded.append(canonical_member)
            if canonical_member not in captured:
                uncaptured.append(member.full_name)
    checked = profile.model_copy(update={"repos": tuple(expanded)})
    findings.extend(
        await validate_application(
            checked, _MapResolver({**{name: () for name in uncaptured}, **captured})
        )
    )
    findings.extend(
        Finding(
            severity="warning",
            code="provisional-services",
            detail=f"repo services mined, not yet adopted: {repo_root}",
        )
        for repo_root in sorted(set(expanded) & provisional)
    )
    findings.extend(
        Finding(
            severity="warning",
            code="uncaptured-repo",
            detail=f"repo visible but never captured: {repo_root}",
        )
        for repo_root in sorted(set(uncaptured))
    )
    findings.extend(validate_bindings(profile.systems))
    catalog_rows = await services.datasources.list_for_tenant(tenant_id)
    catalog_ids = {row.datasource_id for row in catalog_rows}
    combined_systems: list[dict[str, str]] = [
        {
            "datasource_id": row.datasource_id,
            "dialect": row.dialect,
            "credential": row.credential,
            "schemas": ",".join(row.schemas),
            "tables": ",".join(row.tables),
            "verified": "true" if row.verified else "false",
        }
        for row in catalog_rows
    ] + [
        dict(entry)
        for entry in profile.systems
        if entry.get("datasource_id", "").strip() not in catalog_ids
    ]
    in_scope = set(expanded)
    findings.extend(
        validate_repo_datasources(
            combined_systems,
            {row.repo_root: row for row in rows if row.repo_root in in_scope},
        )
    )
    logger.info(
        "application validated tenant_id=%s name=%s findings=%d",
        tenant_id,
        name,
        len(findings),
    )
    return findings


def _datasource_dialect(raw: str) -> DatabaseDialect:
    """Closed dialect parse. Unknown dialects refuse with a named error."""
    try:
        return DatabaseDialect(raw.strip().lower() or "postgresql")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"unknown dialect: {raw.strip()}") from exc


async def _application_or_404(
    services: OperatorServices, tenant_id: str, name: str
) -> ApplicationProfile:
    """One application profile, or 404 when never onboarded."""
    profile = await services.applications.get(tenant_id, name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    return profile


def _binding_or_404(profile: ApplicationProfile, datasource_id: str) -> DatasourceBinding:
    """One decoded binding, or 404/400 when missing or off-shape."""
    for entry in profile.systems:
        if entry.get("datasource_id", "").strip() == datasource_id:
            try:
                return decode_binding(entry)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise HTTPException(status_code=404, detail=f"unknown datasource: {datasource_id}")


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/datasources/propose",
    response_model=SchemaMapProposal,
)
@traced("edge.operator.datasource.propose")
@timed("edge.operator.datasource.propose")
async def propose_datasource(
    request: Request, operator_id: str, tenant_id: str, name: str, body: ProposeDatasourceBody
) -> SchemaMapProposal:
    """List what a stored connection can see. Reads live schemas, writes nothing.

    Tables display schema-qualified. A grant refusal aborts fail-closed with
    a 403 naming the qualified table: knowing the shape is not the data, and
    a missing table the investigation needs escalates to a human (scope
    narrowing or grant review), never to a silent partial proposal.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    await _application_or_404(services, tenant_id, name)
    plaintext = await services.credentials.fetch_plaintext(tenant_id, body.credential.strip())
    if plaintext is None:
        raise HTTPException(status_code=404, detail=f"unknown credential: {body.credential}")
    dialect = _datasource_dialect(body.dialect)
    result = await require_services(request).catalog.capture(
        DatabaseCatalogRequest(
            tenant_id=tenant_id,
            source=DatasourceRef(
                datasource_id=body.datasource_id.strip(),
                dialect=dialect,
                dsn=SecretStr(plaintext.decode("utf-8", errors="replace")),
            ),
            force_refresh=True,
        )
    )
    tables = sorted(
        {
            f"{table.table_ref.schema_name}.{table.table_ref.table_name}"
            if table.table_ref.schema_name
            else table.table_ref.table_name
            for table in result.tables
        }
    )
    logger.info(
        "datasource proposed tenant_id=%s name=%s datasource_id=%s tables=%d truncated=%s",
        tenant_id,
        name,
        body.datasource_id,
        len(tables),
        result.truncated,
    )
    return SchemaMapProposal(
        datasource_id=body.datasource_id.strip(),
        dialect=dialect.value,
        tables=tables,
        truncated=result.truncated,
        limitation_code=result.limitation_code,
    )


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/datasources/approve",
    response_model=DatasourceBinding,
)
@traced("edge.operator.datasource.approve")
@timed("edge.operator.datasource.approve")
async def approve_datasource(
    request: Request, operator_id: str, tenant_id: str, name: str, body: ApproveDatasourceBody
) -> DatasourceBinding:
    """Record the approved scope for one datasource. Scope edits unverify."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await _application_or_404(services, tenant_id, name)
    try:
        binding = decode_binding(
            {
                "datasource_id": body.datasource_id.strip(),
                "dialect": body.dialect,
                "credential": body.credential.strip(),
                "schemas": ",".join(body.schemas),
                "tables": ",".join(body.tables),
                "verified": "false",
            }
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        current = _binding_or_404(profile, binding.datasource_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        current = None
    if (
        current is not None
        and current.schemas == binding.schemas
        and current.tables == binding.tables
        and current.credential == binding.credential
        and current.dialect == binding.dialect
    ):
        binding = current
    systems = [
        encode_binding(binding)
        if entry.get("datasource_id", "").strip() == binding.datasource_id
        else dict(entry)
        for entry in profile.systems
    ]
    if all(entry.get("datasource_id", "").strip() != binding.datasource_id for entry in systems):
        systems.append(encode_binding(binding))
    problems = validate_bindings(systems)
    errors = [finding for finding in problems if finding.severity == "error"]
    if errors:
        raise HTTPException(status_code=400, detail=errors[0].detail)
    await services.applications.put(profile.model_copy(update={"systems": tuple(systems)}))
    logger.info(
        "datasource approved tenant_id=%s name=%s datasource_id=%s verified=%s",
        tenant_id,
        name,
        binding.datasource_id,
        binding.verified,
    )
    return binding


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/datasources/verify",
    response_model=DatasourceBinding,
)
@traced("edge.operator.datasource.verify")
@timed("edge.operator.datasource.verify")
async def verify_datasource(
    request: Request, operator_id: str, tenant_id: str, name: str, body: VerifyDatasourceBody
) -> DatasourceBinding:
    """Prove one binding with a bounded live read. Flips verified on success."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await _application_or_404(services, tenant_id, name)
    binding = _binding_or_404(profile, body.datasource_id.strip())
    if not binding.credential:
        raise HTTPException(status_code=400, detail="binding has no credential to probe with")
    plaintext = await services.credentials.fetch_plaintext(tenant_id, binding.credential)
    if plaintext is None:
        raise HTTPException(status_code=404, detail=f"unknown credential: {binding.credential}")
    await require_services(request).catalog.capture(
        DatabaseCatalogRequest(
            tenant_id=tenant_id,
            source=DatasourceRef(
                datasource_id=binding.datasource_id,
                dialect=DatabaseDialect(binding.dialect),
                namespace=binding.schemas[0] if len(binding.schemas) == 1 else None,
                dsn=SecretStr(plaintext.decode("utf-8", errors="replace")),
            ),
            table_allowlist=binding.tables or None,
            force_refresh=True,
        )
    )
    verified = binding.model_copy(update={"verified": True})
    systems = [
        encode_binding(verified)
        if entry.get("datasource_id", "").strip() == verified.datasource_id
        else dict(entry)
        for entry in profile.systems
    ]
    await services.applications.put(profile.model_copy(update={"systems": tuple(systems)}))
    logger.info(
        "datasource verified tenant_id=%s name=%s datasource_id=%s",
        tenant_id,
        name,
        verified.datasource_id,
    )
    return verified


def _remote_url(entry: str) -> str | None:
    """Clone URL for a repo entry. URLs pass through; org/repo gains github."""
    text = entry.strip()
    if "://" in text:
        return text
    parts = text.split("/")
    if len(parts) == 2 and all(part and set(part) <= _SAFE_CHARS for part in parts):
        return f"https://github.com/{text}"
    return None


_SAFE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


def _safe_scope(value: str) -> bool:
    """True when an operator or tenant scope segment is safe to join."""
    return bool(value) and ".." not in value and set(value) <= _SAFE_CHARS


async def _inherited_capture_token(
    services: OperatorServices, tenant_id: str, canonical: str
) -> tuple[SecretStr | None, str]:
    """Profile credential for an already-enumerated repo. Explicit wins; this is fallback only.

    Credentials are captured once at definition: the first profile (by name)
    binding this repo supplies the token. No binding, or only bindings whose
    stored credential is gone, resolves to anonymous — public remotes keep
    working, private ones fail at clone with the existing typed error.
    """
    missing: str = ""
    for profile in await services.applications.list_for_tenant(tenant_id):
        bound = canonical in {root.strip().lower() for root in profile.repos}
        if not bound:
            for row in await services.candidates.list_for_profile(tenant_id, profile.name):
                if row.repo_root == canonical:
                    bound = True
                    break
        if not bound or not profile.credential:
            continue
        plaintext = await services.credentials.fetch_plaintext(tenant_id, profile.credential)
        if plaintext is None:
            missing = missing or profile.credential
            continue
        return SecretStr(plaintext.decode("utf-8", errors="replace")), profile.name
    if missing:
        logger.warning(
            "repo capture refused tenant_id=%s repo_root=%s "
            "reason=unknown-credential credential=%s",
            tenant_id,
            canonical,
            missing,
        )
        raise HTTPException(status_code=400, detail=f"unknown credential: {missing}")
    return None, ""


@router.post(
    "/{operator_id}/tenants/{tenant_id}/repos/capture",
    response_model=RepositoryDetails,
    status_code=201,
)
@traced("edge.operator.repo.capture")
@timed("edge.operator.repo.capture")
async def capture_repo(
    request: Request, operator_id: str, tenant_id: str, body: CaptureRepoBody
) -> RepositoryDetails:
    """Clone one repo for evidence and record it. Curated services asserted.

    The credential is captured once at definition, not per click: an
    explicit body credential wins, an empty one inherits the bound
    profile's stored token, and no binding means anonymous (public
    remotes only).
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    logger.debug(
        "repo capture requested tenant_id=%s remote=%s branch=%s has_credential=%s",
        tenant_id,
        body.remote,
        body.branch or "",
        bool(body.credential),
    )
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        logger.warning(
            "repo capture refused tenant_id=%s remote=%s reason=unknown-tenant operator_id=%s",
            tenant_id,
            body.remote,
            operator_id,
        )
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    canonical = _canonical_root(body.remote)
    remote_url = _remote_url(body.remote)
    segments = canonical.split("/")
    if (
        remote_url is None
        or len(segments) != 2
        or not all(part and set(part) <= _SAFE_CHARS and ".." not in part for part in segments)
    ):
        logger.warning(
            "repo capture refused tenant_id=%s remote=%s reason=not-clonable",
            tenant_id,
            body.remote,
        )
        raise HTTPException(status_code=400, detail="not a clonable remote")
    token: SecretStr | None = None
    if body.credential:
        plaintext = await services.credentials.fetch_plaintext(tenant_id, body.credential.strip())
        if plaintext is None:
            logger.warning(
                "repo capture refused tenant_id=%s repo_root=%s "
                "reason=unknown-credential credential=%s",
                tenant_id,
                canonical,
                body.credential,
            )
            raise HTTPException(status_code=400, detail=f"unknown credential: {body.credential}")
        token = SecretStr(plaintext.decode("utf-8", errors="replace"))
        logger.debug(
            "repo capture token tenant_id=%s repo_root=%s source=%s",
            tenant_id,
            canonical,
            "explicit",
        )
    else:
        token, source = await _inherited_capture_token(services, tenant_id, canonical)
        logger.debug(
            "repo capture token tenant_id=%s repo_root=%s source=%s",
            tenant_id,
            canonical,
            f"profile:{source}" if source else "anonymous",
        )
    if body.remote_id.strip():
        for row in await services.registry.list_for_tenant(tenant_id):
            if (
                str((row.evidence or {}).get("remote_id", "")) == body.remote_id.strip()
                and row.repo_root != canonical
            ):
                logger.warning(
                    "repo capture refused tenant_id=%s repo_root=%s reason=already-recorded as=%s",
                    tenant_id,
                    canonical,
                    row.repo_root,
                )
                raise HTTPException(
                    status_code=409,
                    detail=f"already recorded as {row.repo_root}",
                )
    dest = _checkout_dir(operator_id, tenant_id, canonical)
    if dest is None:
        logger.warning(
            "repo capture refused tenant_id=%s repo_root=%s reason=unsafe-scope",
            tenant_id,
            canonical,
        )
        raise HTTPException(status_code=400, detail="not a clonable remote")
    try:
        sweep_ephemeral_checkouts(clone_base())
    except Exception:
        logger.warning("ephemeral sweep failed tenant_id=%s", tenant_id, exc_info=True)
    branch_name = body.branch.strip()
    clone_idempotency = (request.headers.get("idempotency-key", "") or "").strip()
    clone_run_id = uuid.uuid4().hex
    clone_store = services.clone_runs
    if clone_store is not None:
        from inquest.operator.run_records import CloneRunRecord

        await clone_store.put(
            CloneRunRecord(
                tenant_id=tenant_id,
                repo_root=canonical,
                branch=branch_name,
                run_id=clone_run_id,
                remote_url=remote_url,
                state="cloning",
                idempotency_key=clone_idempotency,
            )
        )
    try:
        with hold_clone_lock(dest):
            result = await run_blocking(
                require_clone_port(request).clone,
                remote_url,
                dest,
                body.branch.strip() or None,
                token,
                120.0,
            )
    except CloneBusy as exc:
        logger.warning(
            "repo capture failed tenant_id=%s repo_root=%s reason=clone-busy",
            tenant_id,
            canonical,
            exc_info=True,
        )
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CloneAuthFailed as exc:
        logger.warning(
            "repo capture failed tenant_id=%s repo_root=%s reason=clone-auth-failed",
            tenant_id,
            canonical,
            exc_info=True,
        )
        raise HTTPException(status_code=400, detail="stored token is no longer valid") from exc
    except CloneTimeout as exc:
        logger.warning(
            "repo capture failed tenant_id=%s repo_root=%s reason=clone-timeout",
            tenant_id,
            canonical,
            exc_info=True,
        )
        raise HTTPException(status_code=504, detail="clone exceeded its deadline") from exc
    except CloneFailed as exc:
        logger.warning(
            "repo capture failed tenant_id=%s repo_root=%s reason=clone-failed",
            tenant_id,
            canonical,
            exc_info=True,
        )
        if clone_store is not None:
            from inquest.operator.run_records import CloneRunRecord

            await clone_store.put(
                CloneRunRecord(
                    tenant_id=tenant_id,
                    repo_root=canonical,
                    branch=branch_name,
                    run_id=clone_run_id,
                    remote_url=remote_url,
                    state="failed",
                    detail=str(exc)[:500],
                    idempotency_key=clone_idempotency,
                )
            )
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    asserted_services = (
        None
        if body.services is None
        else tuple(part for part in (item.strip() for item in body.services) if part)
    )
    asserted_datasources = (
        None
        if body.datasources is None
        else tuple(part for part in (item.strip() for item in body.datasources) if part)
    )
    asserted_provides = (
        None
        if body.provides is None
        else tuple(part for part in (item.strip() for item in body.provides) if part)
    )
    mined_services: tuple[str, ...] = ()
    mined_datasources: tuple[str, ...] = ()
    mined_provides: tuple[str, ...] = ()
    if body.services is None or body.datasources is None or body.provides is None:
        mined_services, mined_datasources, mined_provides = await run_blocking(
            mine_provisional, dest, canonical
        )
    services_final = mined_services if body.services is None else asserted_services or ()
    datasources_final = (
        mined_datasources if body.datasources is None else asserted_datasources or ()
    )
    provides_final = mined_provides if body.provides is None else asserted_provides or ()
    kind_final = body.kind or "library"
    kind_source = "asserted" if body.kind else "default"
    ensured, skipped_kinds = await ensure_catalog_entries(
        services.datasources, tenant_id, mined_datasources
    )
    named = await run_blocking(extract_named_datasources, dest)
    ensured_named, skipped_named = await ensure_named_entries(
        services.datasources,
        tenant_id,
        tuple((entry.name, entry.kind, entry.database) for entry in named),
    )
    jndi_claims: dict[str, list[str]] = {
        entry.name: [] for entry in named if "jndi-lookup" in entry.source
    }
    evidence: dict[str, object] = {
        "branch": result.branch,
        "remote_id": body.remote_id.strip(),
        "display_root": body.remote.strip().removesuffix(".git").strip("/"),
        "kind_source": kind_source,
    }
    if body.services is None or body.datasources is None:
        evidence["provisional"] = True
        evidence["mined_services"] = list(mined_services)
        evidence["mined_datasources"] = list(mined_datasources)
        evidence["mined_provides"] = list(mined_provides)
    if ensured:
        evidence["catalog_ensured"] = ensured
    if skipped_kinds:
        evidence["catalog_skipped_unsupported"] = skipped_kinds
    if ensured_named:
        evidence["catalog_named_ensured"] = ensured_named
    if skipped_named:
        evidence["catalog_named_skipped"] = skipped_named
    if named:
        evidence["named_datasources"] = [
            {
                "name": entry.name,
                "kind": entry.kind,
                "hosts": [host.model_dump() for host in entry.hosts],
                "database": entry.database,
                "failover": entry.failover,
                "load_balance": entry.load_balance,
                "source": entry.source,
            }
            for entry in named
        ]
    details = onboard_repository(
        tenant_id,
        canonical,
        body.name.strip() or segments[1],
        services_final,
        datasources_final,
        body.summary,
        kind=kind_final,
        provides=provides_final,
        datasource_schemas=jndi_claims or None,
        source_revision=result.revision_sha,
        evidence=evidence,
    )
    stored = await services.registry.record(details)
    await _recompute_registry_resolution(services, tenant_id, canonical)
    try:
        catalog_ids = {
            row.datasource_id for row in await services.datasources.list_for_tenant(tenant_id)
        }
        fresh = await services.registry.get(tenant_id, canonical)
        if fresh is not None:
            adoptable, _ = partition_adoptable((fresh,), catalog_ids)
            if adoptable:
                stored = await services.registry.record(mark_adopted(adoptable[0]))
                logger.info(
                    "repo capture auto-adopted tenant_id=%s repo_root=%s",
                    tenant_id,
                    canonical,
                )
    except Exception:
        logger.warning(
            "repo capture auto-adopt failed tenant_id=%s repo_root=%s",
            tenant_id,
            canonical,
            exc_info=True,
        )
    if clone_store is not None:
        from inquest.operator.run_records import CloneRunRecord

        await clone_store.put(
            CloneRunRecord(
                tenant_id=tenant_id,
                repo_root=canonical,
                branch=branch_name,
                run_id=clone_run_id,
                remote_url=remote_url,
                state="done",
                revision_sha=result.revision_sha,
                idempotency_key=clone_idempotency,
            )
        )
    logger.info(
        "repo captured tenant_id=%s repo_root=%s revision=%s",
        tenant_id,
        canonical,
        result.revision_sha[:12],
    )
    return stored


async def _recompute_registry_resolution(
    services: OperatorServices, tenant_id: str, repo_root: str
) -> None:
    """Re-resolve every tenant row after a capture and persist flips.

    New arrivals are the only way UNRESOLVED edges gain targets, so the
    whole tenant index recomputes and only digest-changed rows rewrite.
    """
    rows = await services.registry.list_for_tenant(tenant_id)
    before = {row.repo_root: row.registry_digest for row in rows}
    for row in resolve_registry(tuple(rows)):
        if row.registry_digest != before.get(row.repo_root):
            await services.registry.record(row)
    logger.debug(
        "registry resolution recomputed tenant_id=%s repo_root=%s rows=%d",
        tenant_id,
        repo_root,
        len(rows),
    )


async def _run_status(services: OperatorServices, run: OrgCaptureRun) -> OrgRunStatus:
    """Snapshot one run for polling. Stage counts read off the candidates."""
    snapshot = [
        CandidateRead(**row.model_dump())
        for row in await services.candidates.list_for_profile(run.tenant_id, run.app_name)
    ]
    stages: dict[str, int] = {}
    for row in snapshot:
        key = row.stage if row.stage != "done" else row.outcome or "done"
        stages[key] = stages.get(key, 0) + 1
    return OrgRunStatus(
        run_id=run.run_id,
        state=run.state,
        org=run.org,
        truncated=run.truncated,
        detail=run.detail,
        outcomes=[
            OrgRepoOutcome(
                repo_root=outcome.repo_root,
                display_root=outcome.display_root,
                outcome=outcome.outcome,
                revision=outcome.revision,
                detail=outcome.detail,
            )
            for outcome in run.outcomes
        ],
        stages=stages,
        candidates=snapshot,
    )


@router.post(
    "/{operator_id}/tenants/{tenant_id}/applications/{name}/orgs/capture",
    response_model=OrgRunStatus,
    status_code=202,
)
@traced("edge.operator.org.capture")
@timed("edge.operator.org.capture")
async def capture_org(
    request: Request, operator_id: str, tenant_id: str, name: str, body: OrgCaptureBody
) -> OrgRunStatus:
    """Capture one org in one shot. Verifies the token, returns a run handle.

    Enumeration, clone, and record proceed in a detached task at concurrency
    4; the UI polls the status act. A dead token refuses the run before any
    clone; failures land in a listed group with a typed indicator.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    profile = await services.applications.get(tenant_id, name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"unknown application: {name}")
    org = body.org.strip().lower().strip("/")
    if not org or "/" in org:
        raise HTTPException(status_code=400, detail="org names one provider login")
    token: SecretStr | None = None
    if body.credential.strip():
        plaintext = await services.credentials.fetch_plaintext(tenant_id, body.credential.strip())
        if plaintext is None:
            raise HTTPException(status_code=400, detail=f"unknown credential: {body.credential}")
        token = SecretStr(plaintext.decode("utf-8", errors="replace"))
    run = start_run_record(tenant_id, name, org, body.credential.strip(), operator_id)

    async def _supervised() -> None:
        try:
            await run_org_capture(
                run=run,
                org=org,
                token=token,
                github=require_github_client(request),
                clone=require_clone_port(request),
                registry=services.registry,
                applications=services.applications,
                catalog=services.datasources,
            )
        except Exception:
            run.state = "refused"
            run.detail = "run task failed unexpectedly"
            logger.exception("org capture task failed tenant_id=%s org=%s", tenant_id, org)

    task = asyncio.create_task(_supervised())
    task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
    logger.info(
        "org capture started tenant_id=%s name=%s org=%s run_id=%s",
        tenant_id,
        name,
        org,
        run.run_id,
    )
    return await _run_status(services, run)


@router.get(
    "/{operator_id}/tenants/{tenant_id}/orgs/captures/{run_id}",
    response_model=OrgRunStatus,
)
@traced("edge.operator.org.status")
@timed("edge.operator.org.status")
async def org_capture_status(
    request: Request, operator_id: str, tenant_id: str, run_id: str
) -> OrgRunStatus:
    """Polled run state. Stage counts read off the candidates."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    run = get_run(run_id.strip())
    if run is None or run.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail=f"unknown run: {run_id}")
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    return await _run_status(services, run)


def _checkout_dir(operator_id: str, tenant_id: str, canonical: str) -> Path | None:
    """Persistent checkout path. None when any scope segment is unsafe."""
    if not _safe_scope(operator_id):
        return None
    return checkout_dir(operator_id, tenant_id, canonical)


async def _is_admin(request: Request, operator_id: str, tenant_id: str) -> bool:
    """True when the caller may administer the tenant. Root passes outright."""
    try:
        await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    except OperatorAccessError:
        return False
    return True


async def _heal_checkout(
    request: Request, operator_id: str, tenant_id: str, canonical: str
) -> Path | None:
    """Re-clone a registered repo whose checkout is gone. Admin-only self-heal.

    Returns the dest when present or healed; None when the caller must
    capture. Members never trigger clones (the clone act stays admin-only) —
    they get None and the caller keeps its 404 next=capture. Auth failures
    raise 400 naming the credential situation instead of a misleading 404.
    """
    services = require_operator_services(request)
    dest = _checkout_dir(operator_id, tenant_id, canonical)
    if dest is not None and dest.is_dir():
        return dest
    stored = await services.registry.get(tenant_id, canonical)
    if stored is None or dest is None:
        return None
    if not await _is_admin(request, operator_id, tenant_id):
        logger.debug(
            "repo checkout heal skipped tenant_id=%s repo_root=%s reason=member",
            tenant_id,
            canonical,
        )
        return None
    display = str((stored.evidence or {}).get("display_root", "") or canonical)
    remote_url = _remote_url(display) or f"https://github.com/{canonical}"
    token, source = await _inherited_capture_token(services, tenant_id, canonical)
    logger.debug(
        "repo checkout heal requested tenant_id=%s repo_root=%s source=%s",
        tenant_id,
        canonical,
        f"profile:{source}" if source else "anonymous",
    )
    try:
        with hold_clone_lock(dest):
            result = await run_blocking(
                require_clone_port(request).clone,
                remote_url,
                dest,
                None,
                token,
                120.0,
            )
    except CloneBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CloneAuthFailed as exc:
        logger.warning(
            "repo checkout heal failed tenant_id=%s repo_root=%s reason=clone-auth-failed",
            tenant_id,
            canonical,
            exc_info=True,
        )
        raise HTTPException(status_code=400, detail="stored token is no longer valid") from exc
    except CloneTimeout as exc:
        logger.warning(
            "repo checkout heal failed tenant_id=%s repo_root=%s reason=clone-timeout",
            tenant_id,
            canonical,
            exc_info=True,
        )
        raise HTTPException(status_code=504, detail="clone exceeded its deadline") from exc
    except CloneFailed as exc:
        logger.warning(
            "repo checkout heal failed tenant_id=%s repo_root=%s reason=clone-failed",
            tenant_id,
            canonical,
            exc_info=True,
        )
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    logger.info(
        "repo checkout healed tenant_id=%s repo_root=%s revision=%s",
        tenant_id,
        canonical,
        result.revision_sha[:12] if result.revision_sha else "",
    )
    return dest


_MAX_SCAN_XML_FILES = 32
"""Mapper and descriptor files read per scan. Counted, never all of them."""

_MAX_SCAN_XML_BYTES = 65536
"""Per-XML-file read cap. Larger files are skipped, never truncated mid-parse."""


def _scan_xml_documents(dest: Path) -> list[JavaDbMappingDocument]:
    """Mapper and descriptor documents for the mapping extractors. Bounded."""
    documents: list[JavaDbMappingDocument] = []
    for path in sorted(dest.rglob("*.xml")):
        if len(documents) >= _MAX_SCAN_XML_FILES:
            break
        try:
            if path.stat().st_size > _MAX_SCAN_XML_BYTES:
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        documents.append(JavaDbMappingDocument(path=path.relative_to(dest).as_posix(), text=text))
    return documents


def _scan_checkout(tenant_id: str, canonical: str, dest: Path) -> ScanReport:
    """Read one checkout and propose capture content. Pure read, never writes."""
    revision = read_revision(dest)
    corpus = read_checkout(dest)
    capabilities = scan_repo_capabilities(dest)
    facts = CodeFactsService().resolve(
        CodeFactsRequest(
            scope=RevisionScope(repo_ref=canonical, revision=revision),
            documents=list(corpus.facts_docs),
        )
    )
    seen_callees: list[str] = []
    for call in facts.calls:
        if call.callee_name not in seen_callees:
            seen_callees.append(call.callee_name)
        if len(seen_callees) >= 20:
            break
    tables = sorted({ref.table_ref.table_name for ref in facts.db_operations})[:50]
    kinds = list(capabilities.datasource_kinds)
    names = extract_service_names(dest)
    java_result = extract_java_mappings(
        JavaDbMappingRequest(
            documents=[
                JavaDbMappingDocument(path=doc.path, text=doc.text)
                for doc in corpus.facts_docs
                if doc.path.endswith(".java")
            ]
            + _scan_xml_documents(dest)
        )
    )
    python_result = extract_python_mappings(
        PythonDbMappingRequest(
            documents=[
                PythonDbMappingDocument(path=doc.path, text=doc.text)
                for doc in corpus.facts_docs
                if doc.path.endswith(".py")
            ]
        )
    )
    proposal = build_proposal(
        canonical,
        [*java_result.findings, *python_result.findings],
        datasource_kinds=kinds,
        unknown_tables=[*java_result.unknown_tables, *python_result.unknown_tables],
    )
    return ScanReport(
        repo_root=canonical,
        revision=revision,
        languages=list(capabilities.languages),
        datasource_kinds=kinds,
        files_seen=capabilities.files_seen,
        files_skipped=capabilities.files_skipped,
        truncated=capabilities.truncated,
        calls_observed=len(facts.calls),
        top_callees=seen_callees,
        tables_touched=tables,
        proposed_datasources=kinds,
        proposed_owns=list(proposal.owned_tables),
        jndi_datasources=list(capabilities.jndi_datasources),
        proposed_services=[
            ServiceNameProposal(name=proposal.name, source=proposal.source) for proposal in names
        ],
        candidate_terms=list(proposal.candidate_terms),
        mapping_unknown_tables=list(proposal.unknown_tables),
    )


@router.post(
    "/{operator_id}/tenants/{tenant_id}/repos/scan",
    response_model=ScanReport,
)
@traced("edge.operator.repo.scan")
@timed("edge.operator.repo.scan")
async def scan_repo(
    request: Request, operator_id: str, tenant_id: str, body: ScanRepoBody
) -> ScanReport:
    """Scan one captured checkout and propose capture content. Reads only."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    logger.debug(
        "repo scan requested tenant_id=%s remote=%s branch=%s has_credential=%s",
        tenant_id,
        body.remote,
        body.branch or "",
        bool(body.credential),
    )
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        logger.warning(
            "repo scan refused tenant_id=%s remote=%s reason=unknown-tenant operator_id=%s",
            tenant_id,
            body.remote,
            operator_id,
        )
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    canonical = _canonical_root(body.remote)
    dest = await _heal_checkout(request, operator_id, tenant_id, canonical)
    if dest is None:
        stored = await services.registry.get(tenant_id, canonical)
        raw = _checkout_dir(operator_id, tenant_id, canonical)
        logger.warning(
            "repo scan refused tenant_id=%s repo_root=%s "
            "reason=checkout-missing dest=%s exists=%s registered=%s next=capture",
            tenant_id,
            canonical,
            str(raw) if raw is not None else "",
            False,
            stored is not None,
        )
        raise HTTPException(status_code=404, detail=f"repo never captured: {canonical}")
    branch = body.branch.strip()
    if branch:
        stored = await services.registry.get(tenant_id, canonical)
        recorded_branch = str((stored.evidence or {}).get("branch", "")) if stored else ""
        if branch == recorded_branch:
            branch = ""
    if branch:
        if not body.credential.strip():
            logger.warning(
                "repo scan refused tenant_id=%s repo_root=%s "
                "reason=branch-override-no-credential branch=%s",
                tenant_id,
                canonical,
                branch,
            )
            raise HTTPException(
                status_code=400,
                detail="branch override needs a credential for the on-demand clone",
            )
        plaintext = await services.credentials.fetch_plaintext(tenant_id, body.credential.strip())
        if plaintext is None:
            logger.warning(
                "repo scan refused tenant_id=%s repo_root=%s "
                "reason=unknown-credential credential=%s",
                tenant_id,
                canonical,
                body.credential,
            )
            raise HTTPException(status_code=400, detail=f"unknown credential: {body.credential}")
        dest = ephemeral_branch_dir(
            clone_base(), tenant_id, canonical, branch, operator_id=operator_id
        )
        if not dest.is_dir():
            remote_url = f"https://github.com/{canonical}"
            try:
                with hold_clone_lock(dest):
                    await run_blocking(
                        require_clone_port(request).clone,
                        remote_url,
                        dest,
                        branch,
                        SecretStr(plaintext.decode("utf-8", errors="replace")),
                        120.0,
                    )
            except CloneBusy as exc:
                logger.warning(
                    "repo scan failed tenant_id=%s repo_root=%s reason=clone-busy branch=%s",
                    tenant_id,
                    canonical,
                    branch,
                    exc_info=True,
                )
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except CloneAuthFailed as exc:
                logger.warning(
                    "repo scan failed tenant_id=%s repo_root=%s reason=clone-auth-failed branch=%s",
                    tenant_id,
                    canonical,
                    branch,
                    exc_info=True,
                )
                raise HTTPException(
                    status_code=400, detail="stored token is no longer valid"
                ) from exc
            except CloneTimeout as exc:
                logger.warning(
                    "repo scan failed tenant_id=%s repo_root=%s reason=clone-timeout branch=%s",
                    tenant_id,
                    canonical,
                    branch,
                    exc_info=True,
                )
                raise HTTPException(status_code=504, detail="clone exceeded its deadline") from exc
            except CloneFailed as exc:
                logger.warning(
                    "repo scan failed tenant_id=%s repo_root=%s reason=clone-failed branch=%s",
                    tenant_id,
                    canonical,
                    branch,
                    exc_info=True,
                )
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        else:
            try:
                dest.touch()
            except OSError:
                pass
    try:
        report = await run_blocking(_scan_checkout, tenant_id, canonical, dest)
    except (NotADirectoryError, CloneFailed) as exc:
        logger.warning(
            "repo scan failed tenant_id=%s repo_root=%s reason=checkout-unreadable dest=%s",
            tenant_id,
            canonical,
            str(dest),
            exc_info=True,
        )
        raise HTTPException(status_code=502, detail=f"checkout unreadable: {canonical}") from exc
    logger.info(
        "repo scanned tenant_id=%s repo_root=%s revision=%s files_seen=%d",
        tenant_id,
        canonical,
        report.revision[:12] if report.revision else "",
        report.files_seen,
    )
    return report


@traced("operator.repo.key_tables.rank")
@timed("operator.repo.key_tables.rank")
def _key_tables(
    canonical: str,
    dest: Path,
    stored: RepositoryDetails,
    datasource_id: str,
    limit: int,
    snapshot: StoredCatalog | None = None,
) -> KeyTablesReport:
    """Static DDL plus synthesized entity hubs plus mined operations, ranked.

    Entity bindings cover DDL-less estates with DDL winning every conflict,
    so linked-or-not is immaterial to ranking. When static yields zero tables
    but the connected datasource's snapshot identifies some, the snapshot's
    tables rank instead with an estate reason: tables are always identified
    datasource-side, and the repo connection is the link. A stored snapshot
    adds the advisory activity branch: folded velocity and freshness promote,
    trend words explain, and structural order still wins ties. Absent snapshot
    means today's static path, unchanged.
    """
    logger.debug(
        "key tables requested repo_root=%s datasource_id=%s limit=%d",
        canonical,
        datasource_id,
        limit,
    )
    revision = read_revision(dest)
    scope = RevisionScope(repo_ref=canonical, revision=revision)
    corpus = read_checkout(dest)
    facts = CodeFactsService().resolve(
        CodeFactsRequest(
            scope=scope,
            documents=list(corpus.facts_docs),
            datasource_id=datasource_id,
        )
    )
    java_mappings = extract_java_mappings(
        JavaDbMappingRequest(
            documents=[
                JavaDbMappingDocument(path=doc.path, text=doc.text)
                for doc in corpus.facts_docs
                if doc.path.endswith(".java")
            ]
            + [JavaDbMappingDocument(path=doc.path, text=doc.text) for doc in corpus.mapping_docs],
        )
    )
    bindings = bind_entity_tables(
        EntityBindingRequest(
            findings=list(java_mappings.findings),
            configs=list(corpus.configs),
            datasource_id=datasource_id,
        )
    )
    linked = CodeTableLinkService().link(
        CodeTableLinkRequest(
            scope=scope,
            ddl_documents=list(corpus.ddl_docs),
            operations=list(facts.db_operations),
            datasource_id=datasource_id,
            bindings=list(bindings.tables),
        )
    )
    rank_source = list(linked.tables)
    estate_fallback = False
    if not rank_source and snapshot is not None and snapshot.tables:
        claimed = {
            item.casefold() for item in dict(stored.datasource_schemas or {}).get(datasource_id, [])
        }
        if claimed:
            rank_source = [
                table
                for table in snapshot.tables
                if (table.table_ref.schema_name or "").casefold() in claimed
                or (
                    not table.table_ref.schema_name
                    and table.table_ref.table_name.casefold() in claimed
                )
            ]
        else:
            rank_source = list(snapshot.tables)
        estate_fallback = True
        logger.info(
            "key tables estate fallback repo_root=%s datasource_id=%s tables=%d claimed=%d",
            canonical,
            datasource_id,
            len(rank_source),
            len(claimed),
        )
    activity = activity_from_snapshot(snapshot) if snapshot is not None else {}
    ranked = rank_key_tables(
        rank_source,
        list(facts.db_operations),
        owns=tuple(stored.owns),
        activity=activity,
        at=datetime.now(UTC),
    )
    if estate_fallback:
        ranked = [
            entry
            if entry.reasons
            else KeyTableRank(table=entry.table, score=entry.score, reasons=("estate",))
            for entry in ranked
        ]
    entries = [
        KeyTableEntry(
            table_name=entry.table.table_name,
            score=entry.score,
            reasons=list(entry.reasons),
        )
        for entry in ranked[:limit]
    ]
    logger.info(
        "key tables ranked repo_root=%s tables=%d truncated=%s",
        canonical,
        len(entries),
        len(ranked) > limit,
    )
    return KeyTablesReport(
        repo_root=canonical,
        revision=revision,
        datasource_id=datasource_id,
        tables=entries,
        truncated=len(ranked) > limit,
    )


@router.post(
    "/{operator_id}/tenants/{tenant_id}/repos/{repo_path:path}/key-tables",
    response_model=KeyTablesReport,
)
@traced("edge.operator.repo.key_tables")
@timed("edge.operator.repo.key_tables")
async def key_tables(
    request: Request, operator_id: str, tenant_id: str, repo_path: str, body: KeyTablesBody
) -> KeyTablesReport:
    """Rank the key tables of one captured checkout. Reads only, members welcome."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    logger.debug(
        "key tables requested tenant_id=%s repo_path=%s datasource_id=%s limit=%d",
        tenant_id,
        repo_path,
        body.datasource_id,
        body.limit,
    )
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        logger.warning(
            "key tables refused tenant_id=%s repo_path=%s reason=unknown-tenant operator_id=%s",
            tenant_id,
            repo_path,
            operator_id,
        )
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    canonical = _canonical_root(repo_path)
    stored = await services.registry.get(tenant_id, canonical)
    if stored is None:
        logger.warning(
            "key tables refused tenant_id=%s repo_root=%s reason=repo-never-captured next=capture",
            tenant_id,
            canonical,
        )
        raise HTTPException(status_code=404, detail=f"repo never captured: {canonical}")
    dest = await _heal_checkout(request, operator_id, tenant_id, canonical)
    if dest is None:
        raw = _checkout_dir(operator_id, tenant_id, canonical)
        logger.warning(
            "key tables refused tenant_id=%s repo_root=%s "
            "reason=checkout-missing dest=%s exists=%s next=capture",
            tenant_id,
            canonical,
            str(raw) if raw is not None else "",
            False,
        )
        raise HTTPException(status_code=404, detail=f"checkout missing: {canonical}")
    datasource_id = body.datasource_id.strip() or "default"
    snapshot = await require_services(request).catalog.read_snapshot(tenant_id, datasource_id)
    try:
        return await run_blocking(
            _key_tables,
            canonical,
            dest,
            stored,
            datasource_id,
            body.limit,
            snapshot,
        )
    except (NotADirectoryError, CloneFailed) as exc:
        logger.warning(
            "key tables failed tenant_id=%s repo_root=%s reason=checkout-unreadable",
            tenant_id,
            canonical,
            exc_info=True,
        )
        raise HTTPException(status_code=502, detail=f"checkout unreadable: {canonical}") from exc


@router.get(
    "/{operator_id}/tenants/{tenant_id}/repos",
    response_model=list[RepositoryDetails],
)
@traced("edge.operator.repo.list")
@timed("edge.operator.repo.list")
async def list_repos(request: Request, operator_id: str, tenant_id: str) -> list[RepositoryDetails]:
    """List captured repos. Tenant members read; mutation stays admin-only."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=False)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    return await services.registry.list_for_tenant(tenant_id)


@router.patch(
    "/{operator_id}/tenants/{tenant_id}/repos/{repo_path:path}",
    response_model=RepositoryDetails,
)
@traced("edge.operator.repo.patch")
@timed("edge.operator.repo.patch")
async def patch_repo(
    request: Request, operator_id: str, tenant_id: str, repo_path: str, body: PatchRepoBody
) -> RepositoryDetails:
    """Apply curated capture content. Anchor never changes."""
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    canonical = _canonical_root(repo_path)
    stored = await services.registry.get(tenant_id, canonical)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"repo never captured: {canonical}")
    schemas: dict[str, list[str]] | None = None
    if body.datasource_schemas is not None:
        schemas = {}
        for key, value in body.datasource_schemas.items():
            datasource_id = str(key).strip()
            claimed = sorted({str(item).strip() for item in value if str(item).strip()})
            if not datasource_id or len(claimed) != len(list(value)):
                raise HTTPException(
                    status_code=400,
                    detail="datasource mapping needs a named datasource and non-blank schemas",
                )
            schemas[datasource_id] = claimed
    ignored: tuple[str, ...] | None = None
    if body.ignored_findings is not None:
        ignored = tuple(
            dict.fromkeys(code.strip() for code in body.ignored_findings if code.strip())
        )
        if len(ignored) != len(body.ignored_findings):
            raise HTTPException(status_code=400, detail="ignored findings need non-blank codes")
    updated = await services.registry.record(
        stored.model_copy(
            update={
                field: value
                for field, value in {
                    # Present keys are authoritative: [] clears, omitted leaves unchanged.
                    "kind": body.kind,
                    "services": None if body.services is None else tuple(body.services),
                    "provides": None if body.provides is None else tuple(body.provides),
                    "datasources": None if body.datasources is None else tuple(body.datasources),
                    "summary": body.summary,
                    "owns": None if body.owns is None else tuple(body.owns),
                    "datasource_schemas": schemas,
                    "ignored_findings": ignored,
                }.items()
                if value is not None
            }
        )
    )
    logger.info("repo capture updated tenant_id=%s repo_root=%s", tenant_id, canonical)
    return updated


@router.post(
    "/{operator_id}/tenants/{tenant_id}/repos/recompute",
    response_model=RecomputeReport,
)
@traced("edge.operator.repo.recompute")
@timed("edge.operator.repo.recompute")
async def recompute_repos(request: Request, operator_id: str, tenant_id: str) -> RecomputeReport:
    """Re-mine provisional rows from their checkouts. Curator edits survive.

    Only rows captured as provisional (mined, never asserted) refresh, and
    only fields still matching their recorded mined values — a curator who
    adopted or corrected a field keeps it. Kind follows route evidence
    (promoted on served endpoints, default library); asserted kinds never
    move. Rows without a checkout on disk report no-checkout; nothing
    re-clones here.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    logger.debug("repo recompute requested tenant_id=%s", tenant_id)
    recomputed: list[str] = []
    skipped_asserted: list[str] = []
    skipped_no_checkout: list[str] = []
    failed: list[str] = []
    for stored in await services.registry.list_for_tenant(tenant_id):
        evidence = dict(stored.evidence or {})
        if evidence.get("provisional") is not True:
            skipped_asserted.append(stored.repo_root)
            continue
        dest = _checkout_dir(operator_id, tenant_id, stored.repo_root)
        if dest is None or not dest.is_dir():
            skipped_no_checkout.append(stored.repo_root)
            continue
        try:
            mined_services, mined_datasources, mined_provides = await run_blocking(
                mine_provisional, dest, stored.repo_root
            )
            refreshed = refresh_provisional_row(
                stored, mined_services, mined_datasources, mined_provides
            )
            current = refreshed or stored
            kinded = refresh_kind(current, await run_blocking(has_route_signal, dest))
            final = kinded or refreshed
            if final is not None:
                await services.registry.record(final)
                recomputed.append(stored.repo_root)
        except Exception:
            logger.warning(
                "repo recompute failed tenant_id=%s repo_root=%s",
                tenant_id,
                stored.repo_root,
                exc_info=True,
            )
            failed.append(stored.repo_root)
    await _recompute_registry_resolution(services, tenant_id, "")
    logger.info(
        "repo recompute finished tenant_id=%s recomputed=%d asserted=%d no_checkout=%d failed=%d",
        tenant_id,
        len(recomputed),
        len(skipped_asserted),
        len(skipped_no_checkout),
        len(failed),
    )
    return RecomputeReport(
        tenant_id=tenant_id,
        recomputed=sorted(recomputed),
        skipped_asserted=sorted(skipped_asserted),
        skipped_no_checkout=sorted(skipped_no_checkout),
        failed=sorted(failed),
    )


@router.post(
    "/{operator_id}/tenants/{tenant_id}/repos/adopt",
    response_model=AdoptReport,
)
@traced("edge.operator.repo.adopt")
@timed("edge.operator.repo.adopt")
async def adopt_repos(
    request: Request, operator_id: str, tenant_id: str, body: AdoptBody
) -> AdoptReport:
    """Adopt high-confidence provisional rows. Dry run unless asked.

    Eligible means provisional plus services or provides present, no
    UNRESOLVED edges, and every associated datasource bound in the tenant
    catalog (or the row ignores unbound-datasource). Apply flips provisional
    to False and re-stamps; everything else reports its reasons untouched.
    """
    await _may_use_tenant(request, operator_id, tenant_id, admin=True)
    services = require_operator_services(request)
    tenant = await services.tenants.get(tenant_id)
    if tenant is None or tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {tenant_id}")
    catalog_ids = {
        row.datasource_id for row in await services.datasources.list_for_tenant(tenant_id)
    }
    logger.debug("repo adopt requested tenant_id=%s dry_run=%s", tenant_id, body.dry_run)
    adopted: list[str] = []
    ineligible: list[AdoptBlock] = []
    adoptable, blocked = partition_adoptable(
        tuple(await services.registry.list_for_tenant(tenant_id)), catalog_ids
    )
    for repo_root, reasons in blocked:
        ineligible.append(AdoptBlock(repo_root=repo_root, reasons=reasons))
    if body.dry_run:
        adopted.extend(row.repo_root for row in adoptable)
    else:
        for stored in adoptable:
            try:
                await services.registry.record(mark_adopted(stored))
                adopted.append(stored.repo_root)
            except Exception:
                logger.warning(
                    "repo adopt failed tenant_id=%s repo_root=%s",
                    tenant_id,
                    stored.repo_root,
                    exc_info=True,
                )
                ineligible.append(AdoptBlock(repo_root=stored.repo_root, reasons=["record-failed"]))
    logger.info(
        "repo adopt finished tenant_id=%s dry_run=%s adopted=%d ineligible=%d",
        tenant_id,
        body.dry_run,
        len(adopted),
        len(ineligible),
    )
    return AdoptReport(
        tenant_id=tenant_id,
        dry_run=body.dry_run,
        adopted=sorted(adopted),
        ineligible=sorted(ineligible, key=lambda block: block.repo_root),
    )


@router.post("/memberships", response_model=Membership, status_code=201)
@traced("edge.operator.membership.grant")
@timed("edge.operator.membership.grant")
async def grant_membership(request: Request, body: GrantMembershipBody) -> Membership:
    """Record one membership grant. Granter must be tenant admin or root."""
    return await _grant_membership(request, "", body)


@router.post("/{operator_id}/memberships", response_model=Membership, status_code=201)
@traced("edge.operator.membership.grant.scoped")
@timed("edge.operator.membership.grant.scoped")
async def grant_membership_scoped(
    request: Request, operator_id: str, body: GrantMembershipBody
) -> Membership:
    """Operator-scoped grant alias. Path operator must own the tenant."""
    return await _grant_membership(request, operator_id, body)


async def _grant_membership(
    request: Request, operator_id: str, body: GrantMembershipBody
) -> Membership:
    """Shared grant flow for both the bare and operator-scoped paths."""
    require_actor(request, body.granted_by)
    services = require_operator_services(request)
    logger.debug(
        "operator membership grant requested tenant_id=%s user_id=%s",
        body.tenant_id,
        body.user_id,
    )
    tenant = await services.tenants.get(body.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {body.tenant_id}")
    if operator_id and tenant.operator_id != operator_id:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {body.tenant_id}")
    user = await services.users.get(body.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail=f"unknown user: {body.user_id}")
    if user.operator_id != tenant.operator_id:
        raise HTTPException(
            status_code=400,
            detail=f"user and tenant owned by different operators: {body.user_id}",
        )
    await _authorize_route(request, tenant.operator_id, body.tenant_id, body.granted_by)
    stored = await services.memberships.grant(
        Membership(
            tenant_id=body.tenant_id,
            user_id=body.user_id,
            is_admin=body.is_admin,
            is_default=body.is_default,
            granted_by=body.granted_by,
            reason=body.reason,
        )
    )
    logger.info(
        "operator membership granted tenant_id=%s user_id=%s",
        stored.tenant_id,
        stored.user_id,
    )
    return stored


@router.post("/memberships/revoke")
@traced("edge.operator.membership.revoke")
@timed("edge.operator.membership.revoke")
async def revoke_membership(request: Request, body: RevokeMembershipBody) -> dict[str, bool]:
    """Stamp one revocation. Revoker must be tenant admin or root."""
    require_actor(request, body.revoked_by)
    services = require_operator_services(request)
    tenant = await services.tenants.get(body.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail=f"unknown tenant: {body.tenant_id}")
    await _authorize_route(request, tenant.operator_id, body.tenant_id, body.revoked_by)
    revoked = await services.memberships.revoke(body.tenant_id, body.user_id)
    logger.info(
        "operator membership revoke tenant_id=%s user_id=%s revoked=%s",
        body.tenant_id,
        body.user_id,
        revoked,
    )
    return {"revoked": revoked}


@router.get("/memberships", response_model=list[Membership])
@traced("edge.operator.membership.list")
@timed("edge.operator.membership.list")
async def list_memberships(
    request: Request, user_id: str = "", tenant_id: str = ""
) -> list[Membership]:
    """List memberships by user or by tenant. Scoped to the session."""
    session = require_session(request)
    services = require_operator_services(request)
    if user_id:
        if not session.is_root:
            require_actor(request, user_id)
        return await services.memberships.list_for_user(user_id)
    if tenant_id:
        if not session.is_root:
            require_tenant(request, tenant_id)
        return await services.memberships.list_for_tenant(tenant_id)
    raise HTTPException(status_code=400, detail="user_id or tenant_id is required")


@router.post("/session/resolve", response_model=SessionContext)
@traced("edge.operator.session.resolve")
@timed("edge.operator.session.resolve")
async def resolve_session_route(request: Request, body: ResolveSessionBody) -> SessionContext:
    """Resolve one session. Empty tenant_id resolves the user's default."""
    require_actor(request, body.user_id)
    services = require_operator_services(request)
    rows = await services.memberships.list_for_user(body.user_id)
    tenant_id = body.tenant_id
    if not tenant_id:
        defaults = [row for row in rows if row.is_default and row.revoked_at is None]
        if not defaults:
            raise HTTPException(status_code=403, detail="no default tenant for user")
        tenant_id = defaults[0].tenant_id
    session = resolve_session(tenant_id, body.user_id, tuple(rows))
    logger.info(
        "operator session resolved tenant_id=%s user_id=%s", session.tenant_id, session.user_id
    )
    return session


@router.get("/{operator_id}", response_model=OperatorDetail)
@traced("edge.operator.get")
@timed("edge.operator.get")
async def get_operator(request: Request, operator_id: str) -> OperatorDetail:
    """Return one operator with its tenants and users.

    The single UI bootstrap call: existing tenant-ids plus every user's
    role-tenant pairs. Registered last: FastAPI matches in order, so the
    static single-segment paths above (``/memberships``) win over this
    path parameter.
    """
    await require_operator(request, operator_id)
    services = require_operator_services(request)
    stored = await services.operators.get(operator_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"unknown operator: {operator_id}")
    tenants = await services.tenants.list_for_operator(operator_id)
    users = await services.users.list_for_operator(operator_id)
    detail = [
        OperatorUserDetail(
            user=user,
            memberships=await services.memberships.list_for_user(user.user_id),
        )
        for user in users
    ]
    return OperatorDetail(operator=stored, tenants=tenants, users=detail)


@router.post("/{operator_id}/users/{user_id}/credential", response_model=dict)
@traced("edge.operator.credential.set")
@timed("edge.operator.credential.set")
async def set_credential(
    request: Request, operator_id: str, user_id: str, body: SetCredentialBody
) -> dict[str, bool]:
    """Set or reset a user's local password. Admin-or-root act, never echoed."""
    await _may_administer(request, operator_id, user_id)
    try:
        salt_hex, hash_hex = hash_password(body.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"password: {exc}") from exc
    services = require_operator_services(request)
    if not await services.users.set_local_credential(user_id, salt_hex, hash_hex):
        raise HTTPException(status_code=404, detail=f"unknown user: {user_id}")
    logger.info("user credential set user_id=%s", user_id)
    return {"ok": True}


@router.post("/{operator_id}/users/{user_id}/credential/change")
@traced("edge.operator.credential.change")
@timed("edge.operator.credential.change")
async def change_credential(
    request: Request, operator_id: str, user_id: str, body: ChangeCredentialBody
) -> JSONResponse:
    """Self-service password rotation. Current password proves presence."""
    session = await require_operator(request, operator_id)
    if session.is_root or session.user_id != user_id:
        raise OperatorAccessError(AccessReason.NOT_A_MEMBER)
    services = require_operator_services(request)
    credential = await services.users.get_local_credential(user_id)
    if credential is None or not verify_password(body.current_password, credential):
        return JSONResponse(
            status_code=401,
            content={"error": "invalid credentials", "kind": "invalid_credentials"},
        )
    try:
        salt_hex, hash_hex = hash_password(body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"new_password: {exc}") from exc
    await services.users.set_local_credential(user_id, salt_hex, hash_hex)
    logger.info("user credential rotated user_id=%s", user_id)
    return JSONResponse(status_code=200, content={"ok": True})


@router.post("/{operator_id}/users/{user_id}/credential/clear", response_model=dict)
@traced("edge.operator.credential.clear")
@timed("edge.operator.credential.clear")
async def clear_credential(request: Request, operator_id: str, user_id: str) -> dict[str, bool]:
    """Remove a user's local password. Hard cutover to SSO-only."""
    await _may_administer(request, operator_id, user_id)
    services = require_operator_services(request)
    cleared = await services.users.clear_local_credential(user_id)
    logger.info("user credential cleared user_id=%s cleared=%s", user_id, cleared)
    return {"cleared": cleared}


@router.post("/{operator_id}/users/{user_id}/local", response_model=dict)
@traced("edge.operator.local.flag")
@timed("edge.operator.local.flag")
async def set_local_disabled(
    request: Request, operator_id: str, user_id: str, body: SetLocalDisabledBody
) -> dict[str, object]:
    """Cut a user over to SSO-only or back. Reversible; hash stays stored."""
    await _may_administer(request, operator_id, user_id)
    services = require_operator_services(request)
    if not await services.users.set_local_disabled(user_id, body.disabled):
        raise HTTPException(status_code=404, detail=f"unknown user: {user_id}")
    logger.info("user local_disabled=%s user_id=%s", body.disabled, user_id)
    return {"user_id": user_id, "disabled": body.disabled}


@router.post("/{operator_id}/credential", response_model=dict)
@traced("edge.operator.root_credential.rotate")
@timed("edge.operator.root_credential.rotate")
async def rotate_root_credential(
    request: Request, operator_id: str, body: SetCredentialBody
) -> dict[str, bool]:
    """Rotate the operator root password. Root sessions only."""
    session = require_session(request)
    if not session.is_root or session.user_id != operator_id:
        raise OperatorAccessError(AccessReason.NOT_A_MEMBER)
    try:
        salt_hex, hash_hex = hash_password(body.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"password: {exc}") from exc
    services = require_operator_services(request)
    await services.operators.set_local_credential(operator_id, salt_hex, hash_hex)
    logger.info("operator root credential rotated id=%s", operator_id)
    return {"ok": True}


_SSO_SECRET_NAME = "sso-client-secret"


async def _root_doors_active(request: Request, operator_id: str) -> tuple[bool, bool]:
    """Which root doors are live: local (hash present, not disabled) and SSO.

    SSO counts only when the mechanism is fully configured, a subject is
    bound, and a client secret is stored. Callers refusing a last-door
    removal run this before and after the change.
    """
    services = require_operator_services(request)
    credential = await services.operators.get_local_credential(operator_id)
    local = credential is not None and bool(credential.hash_hex) and not credential.local_disabled
    operator = await services.operators.get(operator_id)
    sso = False
    if operator is not None and operator.sso_kind is not None:
        try:
            check_sso_config(
                operator.sso_kind,
                operator.sso_issuer,
                operator.sso_client_id,
                operator.sso_tenant_hint,
            )
        except ValueError:
            pass
        else:
            bound = bool(operator.external_subject and operator.external_issuer)
            secret = await services.operator_secrets.fetch_plaintext(operator_id, _SSO_SECRET_NAME)
            sso = bound and secret is not None
    return local, sso


def _require_root_session(request: Request, operator_id: str) -> None:
    """Root sessions only, bound to the path operator. Never a user session."""
    from inquest.edge.enforcement import require_session

    session = require_session(request)
    if not session.is_root or session.user_id != operator_id:
        raise OperatorAccessError(AccessReason.NOT_A_MEMBER)


@router.patch("/{operator_id}", response_model=Operator)
@traced("edge.operator.patch")
@timed("edge.operator.patch")
async def patch_operator(request: Request, operator_id: str, body: PatchOperatorBody) -> Operator:
    """Update operator profile. Prefix immutable; SSO pair enables or disables."""
    _require_root_session(request, operator_id)
    services = require_operator_services(request)
    operator = await services.operators.get(operator_id)
    if operator is None:
        raise HTTPException(status_code=404, detail=f"unknown operator: {operator_id}")
    if body.tenant_prefix is not None and body.tenant_prefix != operator.tenant_prefix:
        raise HTTPException(
            status_code=400,
            detail="tenant prefix is immutable once stamped",
        )
    subject = (
        body.external_subject if body.external_subject is not None else operator.external_subject
    )
    issuer = body.external_issuer if body.external_issuer is not None else operator.external_issuer
    if bool(subject) != bool(issuer):
        raise HTTPException(
            status_code=400,
            detail="sso binding needs both subject and issuer, or neither",
        )
    if subject and issuer:
        clash = await services.users.get_by_external(subject, issuer)
        if clash is not None and clash.operator_id == operator_id:
            raise HTTPException(
                status_code=409,
                detail="subject already bound to a user of this operator",
            )
    if body.disable_sso and (
        body.sso_kind is not None
        or body.sso_issuer is not None
        or body.sso_client_id is not None
        or body.sso_tenant_hint is not None
    ):
        raise HTTPException(
            status_code=400,
            detail="disable_sso rejects accompanying sso fields",
        )
    if body.disable_sso:
        kind, sso_issuer, sso_client_id, sso_tenant_hint = None, "", "", ""
    else:
        kind = body.sso_kind if body.sso_kind is not None else operator.sso_kind
        sso_issuer = body.sso_issuer if body.sso_issuer is not None else operator.sso_issuer
        sso_client_id = (
            body.sso_client_id if body.sso_client_id is not None else operator.sso_client_id
        )
        sso_tenant_hint = (
            body.sso_tenant_hint if body.sso_tenant_hint is not None else operator.sso_tenant_hint
        )
        if (
            body.sso_kind is not None
            or body.sso_issuer is not None
            or body.sso_client_id is not None
            or body.sso_tenant_hint is not None
        ):
            try:
                check_sso_config(kind, sso_issuer, sso_client_id, sso_tenant_hint)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"sso: {exc}") from exc
    local_before, sso_before = await _root_doors_active(request, operator_id)
    updated = Operator(
        id=operator.id,
        display_name=body.display_name if body.display_name is not None else operator.display_name,
        contact=body.contact if body.contact is not None else operator.contact,
        tenant_prefix=operator.tenant_prefix,
        sso_kind=kind,
        sso_issuer=sso_issuer,
        sso_client_id=sso_client_id,
        sso_tenant_hint=sso_tenant_hint,
        external_subject=subject,
        external_issuer=issuer,
    )
    sso_after = kind is not None and bool(subject and issuer)
    if (local_before or sso_before) and not local_before and not sso_after:
        raise HTTPException(
            status_code=409,
            detail="refusing to remove the last root door",
        )
    stored = await services.operators.put(updated)
    logger.info("operator patched id=%s", stored.id)
    return stored


@router.post("/{operator_id}/sso/secret", response_model=dict)
@traced("edge.operator.sso_secret.set")
@timed("edge.operator.sso_secret.set")
async def set_operator_sso_secret(
    request: Request, operator_id: str, body: SetOperatorSecretBody
) -> dict[str, bool]:
    """Store one operator secret. Write-only; never returned or logged."""
    _require_root_session(request, operator_id)
    services = require_operator_services(request)
    if await services.operators.get(operator_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown operator: {operator_id}")
    await services.operator_secrets.put(operator_id, body.name, body.plaintext.encode("utf-8"))
    logger.info("operator secret stored id=%s name=%s", operator_id, body.name)
    return {"ok": True}


@router.post("/{operator_id}/local", response_model=dict)
@traced("edge.operator.local.flag")
@timed("edge.operator.local.flag")
async def set_operator_local_disabled(
    request: Request, operator_id: str, body: SetLocalDisabledBody
) -> dict[str, object]:
    """Cut the root over to SSO-only or back. Refuses the last-door removal."""
    _require_root_session(request, operator_id)
    services = require_operator_services(request)
    if body.disabled:
        _, sso_active = await _root_doors_active(request, operator_id)
        if not sso_active:
            raise HTTPException(
                status_code=409,
                detail="refusing to remove the last root door",
            )
    if not await services.operators.set_local_disabled(operator_id, body.disabled):
        raise HTTPException(status_code=404, detail=f"unknown operator: {operator_id}")
    logger.info("operator local_disabled=%s id=%s", body.disabled, operator_id)
    return {"operator_id": operator_id, "disabled": body.disabled}


@router.post("/{operator_id}/credential/clear", response_model=dict)
@traced("edge.operator.root_credential.clear")
@timed("edge.operator.root_credential.clear")
async def clear_root_credential(request: Request, operator_id: str) -> dict[str, bool]:
    """Remove the root password. Hard cutover; refuses the last-door removal."""
    _require_root_session(request, operator_id)
    services = require_operator_services(request)
    _, sso_active = await _root_doors_active(request, operator_id)
    if not sso_active:
        raise HTTPException(
            status_code=409,
            detail="refusing to remove the last root door",
        )
    cleared = await services.operators.clear_local_credential(operator_id)
    logger.info("operator root credential cleared id=%s cleared=%s", operator_id, cleared)
    return {"cleared": cleared}


@router.post("/{operator_id}/users/{user_id}/external/clear", response_model=dict)
@traced("edge.operator.external.clear")
@timed("edge.operator.external.clear")
async def clear_user_external(request: Request, operator_id: str, user_id: str) -> dict[str, bool]:
    """Unlink one user's IdP attestation. Admin-or-root act."""
    await _may_administer(request, operator_id, user_id)
    services = require_operator_services(request)
    cleared = await services.users.clear_external(user_id)
    logger.info("user sso unlinked user_id=%s cleared=%s", user_id, cleared)
    return {"cleared": cleared}


__all__ = [
    "change_credential",
    "clear_credential",
    "compose_tenant_id",
    "create_tenant",
    "create_user",
    "ensure_operator",
    "clear_root_credential",
    "clear_user_external",
    "get_operator",
    "get_tenant",
    "get_user",
    "grant_membership",
    "grant_membership_scoped",
    "list_memberships",
    "patch_operator",
    "resolve_session_route",
    "revoke_membership",
    "rotate_root_credential",
    "set_credential",
    "set_local_disabled",
    "set_operator_local_disabled",
    "set_operator_sso_secret",
    "router",
]
