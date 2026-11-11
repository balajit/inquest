"""Operator HTTP bodies. Requests in, domain models out, never shared."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from inquest.operator.applications import ApplicationProfile
from inquest.operator.model import (
    Membership,
    MembershipRole,
    Operator,
    OperatorUser,
    SsoKind,
    Tenant,
)
from inquest.runtime.db import TableFailure


class EnsureOperatorBody(BaseModel):
    """Ensure one operator. Prefix is captured here, stamped at tenant creation."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, description="Stable operator identity.")
    display_name: str = Field(default="", description="Human-readable name.")
    contact: str = Field(default="", description="Operator contact channel.")
    tenant_prefix: str = Field(
        min_length=1,
        description="Prefix stamped onto every tenant id, e.g. Apple-.",
    )


class CreateTenantBody(BaseModel):
    """Create one tenant under the path operator. Id is composed server-side."""

    model_config = ConfigDict(frozen=True)

    entered: str = Field(
        min_length=1,
        description="Entered suffix; final id is {operator prefix}{entered}.",
    )
    display_name: str = Field(default="", description="Human-readable name.")
    contact: str = Field(default="", description="Tenant channel; HITL fallback link.")


class CreateUserBody(BaseModel):
    """Create one user under the path operator with its first membership.

    Creation implies first membership: the user row and its first grant are
    written together, so no bare suspended user can exist.
    """

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, description="Stable user identity.")
    display_name: str = Field(default="", description="Human-readable name.")
    contact: str = Field(default="", description="Human channel; HITL fallback link.")
    external_subject: str = Field(
        default="", description="Stable provider subject (e.g. Entra oid)."
    )
    external_issuer: str = Field(
        default="", description="Which provider attested it; empty when local-only."
    )
    tenant_id: str = Field(min_length=1, description="First membership target tenant.")
    is_admin: MembershipRole = Field(
        default=MembershipRole.MEMBER, description="Closed role vocabulary."
    )
    is_default: bool = Field(default=True, description="First grant defaults true.")
    granted_by: str = Field(min_length=1, description="Granting id: admin user or operator.")
    reason: str = Field(min_length=1, description="Why, required on every grant.")


class CreateApplicationBody(BaseModel):
    """Onboard one application under the path tenant. Name is immutable."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Unique per tenant, immutable.")
    repos: list[str] = Field(default_factory=list, description="Repo roots.")
    services: list[str] = Field(default_factory=list, description="Asserted services.")
    systems: list[dict[str, str]] = Field(
        default_factory=list, description="Datasource and system pairs."
    )
    owner_team: str = Field(default="", description="Accountable team.")
    contact: str = Field(default="", description="Human channel; HITL fallback link.")
    credential: str = Field(
        default="",
        max_length=128,
        description="Stored credential name used for provider access.",
    )
    orgs: list[str] = Field(
        default_factory=list,
        description="Provider orgs owning this profile's repos.",
    )


class PatchApplicationBody(BaseModel):
    """Update application content. Name and tenant never change."""

    model_config = ConfigDict(frozen=True)

    repos: list[str] | None = Field(default=None)
    services: list[str] | None = Field(default=None)
    systems: list[dict[str, str]] | None = Field(default=None)
    owner_team: str | None = Field(default=None, max_length=256)
    contact: str | None = Field(default=None, max_length=256)
    credential: str | None = Field(
        default=None, max_length=128, description="Empty clears the link."
    )
    orgs: list[str] | None = Field(default=None, description="Empty clears the recorded orgs.")
    status: str | None = Field(default=None, max_length=16)


class ScanRepoBody(BaseModel):
    """Scan one captured checkout. Reads only; proposals, never writes."""

    model_config = ConfigDict(frozen=True)

    remote: str = Field(min_length=1, max_length=512, description="Repo anchor scanned.")
    branch: str = Field(
        default="", max_length=128, description="Non-default branch via ephemeral checkout."
    )
    credential: str = Field(
        default="", max_length=128, description="Stored token for on-demand branch clone."
    )


class CaptureRepoBody(BaseModel):
    """Capture one repo: clone for evidence, record asserted services.

    Omitted services/datasources are mined from the finished checkout and
    recorded provisional, mirroring the chained org path — the author adopts
    them later through scan plus PATCH. An explicit empty list asserts
    proven-empty and skips mining for that field. kind defaults
    server-side (service iff services are known, else library) unless the
    curator overrides it; provides carries library coordinates.
    """

    model_config = ConfigDict(frozen=True)

    remote: str = Field(min_length=1, max_length=512, description="Clone URL or org/repo.")
    branch: str = Field(default="", max_length=128)
    remote_id: str = Field(
        default="", max_length=64, description="Provider repo id for transfer checks."
    )
    name: str = Field(default="", max_length=128, description="Display name override.")
    services: list[str] | None = Field(
        default=None, description="Asserted hosted services; omitted means mine, [] asserts empty."
    )
    datasources: list[str] | None = Field(
        default=None, description="Gateway scope keys; omitted means mine, [] asserts empty."
    )
    kind: Literal["service", "library"] | None = Field(
        default=None, description="Curator override; omitted starts library, routes promote."
    )
    provides: list[str] | None = Field(
        default=None, description="Library coordinates; omitted means none asserted."
    )
    summary: str = Field(default="", max_length=2000)
    credential: str = Field(
        default="",
        max_length=128,
        description="Stored token for private remotes. Empty inherits the bound "
        "profile's credential, else anonymous.",
    )


class ServiceNameProposal(BaseModel):
    """One mined service name with its evidence attached."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Proposed service name.")
    source: str = Field(description="Where it was read.")


class ScanReport(BaseModel):
    """What one captured checkout contains. Proposals, never writes."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(description="Canonical repo anchor scanned.")
    revision: str = Field(description="Pinned revision scanned.")
    languages: list[str] = Field(default_factory=list)
    datasource_kinds: list[str] = Field(default_factory=list)
    files_seen: int = Field(default=0)
    files_skipped: int = Field(default=0)
    truncated: bool = Field(default=False)
    calls_observed: int = Field(default=0)
    top_callees: list[str] = Field(default_factory=list)
    tables_touched: list[str] = Field(default_factory=list)
    proposed_datasources: list[str] = Field(default_factory=list)
    proposed_owns: list[str] = Field(default_factory=list)
    jndi_datasources: list[str] = Field(default_factory=list)
    proposed_services: list[ServiceNameProposal] = Field(default_factory=list)
    candidate_terms: list[str] = Field(default_factory=list)
    mapping_unknown_tables: list[str] = Field(default_factory=list)


class ProposeDatasourceBody(BaseModel):
    """List what a stored connection can see. Reads live schemas, writes nothing."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, max_length=128)
    dialect: str = Field(default="postgresql", max_length=16)
    credential: str = Field(min_length=1, max_length=128)


class SchemaMapProposal(BaseModel):
    """Visible tables for one datasource. The operator picks the scope from this."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(description="Datasource the proposal was read from.")
    dialect: str = Field(description="Dialect the proposal was read with.")
    tables: list[str] = Field(
        default_factory=list,
        description="Visible tables, schema-qualified when the source reports schemas, sorted.",
    )
    truncated: bool = Field(default=False, description="True when ceilings cut the list.")
    limitation_code: str = Field(default="", description="Closed vocab: '' ok, 'truncated'.")


class ApproveDatasourceBody(BaseModel):
    """Record the approved scope for one datasource. Moves through review."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, max_length=128)
    dialect: str = Field(default="postgresql", max_length=16)
    credential: str = Field(default="", max_length=128)
    schemas: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)


class VerifyDatasourceBody(BaseModel):
    """Prove one binding with a bounded live read. Flips verified on success."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, max_length=128)


class KeyTablesBody(BaseModel):
    """Rank the key tables of one captured checkout. Reads only."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(default="default", max_length=128)
    limit: int = Field(default=20, ge=1, le=100)


class KeyTableEntry(BaseModel):
    """One ranked table with its firing signals."""

    model_config = ConfigDict(frozen=True)

    table_name: str = Field(description="Ranked table identity.")
    score: float = Field(description="Hub plus calls plus owns seed, row-dampened.")
    reasons: list[str] = Field(default_factory=list)


class KeyTablesReport(BaseModel):
    """Ranked key tables for one checkout. Advisory only, never admissibility."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(description="Canonical repo anchor ranked.")
    revision: str = Field(description="Pinned revision ranked.")
    datasource_id: str = Field(description="Datasource scope the ranking ran under.")
    tables: list[KeyTableEntry] = Field(default_factory=list)
    truncated: bool = Field(default=False, description="True when the limit cut the list.")


class PatchRepoBody(BaseModel):
    """Apply curated capture content. Repo anchor never changes.

    Present keys are authoritative: an explicit empty list clears the
    field. Omitted keys leave the field unchanged.
    """

    model_config = ConfigDict(frozen=True)

    kind: Literal["service", "library"] | None = Field(default=None)
    services: list[str] | None = Field(default=None)
    provides: list[str] | None = Field(default=None)
    datasources: list[str] | None = Field(default=None)
    summary: str | None = Field(default=None, max_length=2000)
    owns: list[str] | None = Field(default=None)
    datasource_schemas: dict[str, list[str]] | None = Field(
        default=None, description="Datasource id to repo-touched schemas."
    )
    ignored_findings: list[str] | None = Field(
        default=None, description="Finding codes the author explicitly ignored."
    )


class RecomputeReport(BaseModel):
    """Provisional-row refresh outcome. Repo roots per bucket, never payloads."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Owning tenant, always enforced.")
    recomputed: list[str] = Field(
        default_factory=list, description="Roots re-mined from their checkout."
    )
    skipped_asserted: list[str] = Field(
        default_factory=list, description="Non-provisional rows, curator-owned."
    )
    skipped_no_checkout: list[str] = Field(
        default_factory=list, description="Provisional rows with no checkout on disk."
    )
    failed: list[str] = Field(default_factory=list, description="Roots that errored mid-refresh.")


class AdoptBody(BaseModel):
    """Adopt provisional rows. Dry run by default; nothing flips unreviewed."""

    model_config = ConfigDict(frozen=True)

    dry_run: bool = Field(default=True, description="True reports eligibility only.")


class AdoptBlock(BaseModel):
    """One ineligible row with its machine-readable reasons."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(description="Canonical repo anchor.")
    reasons: list[str] = Field(
        default_factory=list,
        description="already-adopted, no-services, unresolved-edges:N, unbound-datasources:ids.",
    )


class AdoptReport(BaseModel):
    """Adoption outcome. Adopted roots plus per-row ineligibility reasons."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Owning tenant, always enforced.")
    dry_run: bool = Field(description="True when nothing was flipped.")
    adopted: list[str] = Field(default_factory=list, description="Roots adopted this call.")
    ineligible: list[AdoptBlock] = Field(default_factory=list)


class SubmitCredentialBody(BaseModel):
    """Store one provider secret. Verified before storage; secret never echoes.

    The db provider carries a full SQLAlchemy DSN in token
    (postgresql+asyncpg:// or oracle+oracledb://); the server probes
    SELECT 1 before routing it to the Bao backend.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, max_length=128)
    token: str = Field(min_length=1, max_length=4096)
    provider: Literal["github", "db"] = Field(default="github")


class CredentialSummary(BaseModel):
    """One stored credential, described. Secret material never included."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Credential name within the tenant.")
    provider: str = Field(description="Provider attested at intake.")
    scopes: list[str] = Field(default_factory=list)


class CaptureInventoryBody(BaseModel):
    """Enumerate what a stored credential can see. Empty names all of it."""

    model_config = ConfigDict(frozen=True)

    credential: str = Field(default="github", description="Stored credential name.")


class InventoryRepo(BaseModel):
    """One visible repo. Identity plus branch, never contents."""

    model_config = ConfigDict(frozen=True)

    full_name: str = Field(description="org/repo.")
    remote_id: str = Field(default="", description="Provider repo id, transfer-stable.")
    default_branch: str = Field(default="")
    private: bool = Field(default=False)


class InventoryOrg(BaseModel):
    """One visible org with its repos. Truncated flags the 1000-cap."""

    model_config = ConfigDict(frozen=True)

    login: str = Field(description="Org login.")
    repos: list[InventoryRepo] = Field(default_factory=list)
    truncated: bool = Field(default=False)


class InventoryResult(BaseModel):
    """Live provider inventory. Stateless; nothing here is stored."""

    model_config = ConfigDict(frozen=True)

    orgs: list[InventoryOrg] = Field(default_factory=list)
    truncated: bool = Field(default=False)


class OrgCaptureBody(BaseModel):
    """Capture one org in one shot. Token verified before enumeration."""

    model_config = ConfigDict(frozen=True)

    org: str = Field(min_length=1, max_length=128, description="Provider org login.")
    credential: str = Field(default="", max_length=128, description="Stored token for clone.")


class OrgRepoOutcome(BaseModel):
    """One repo's fate in a run. Indicators, never secrets."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(description="Canonical lowercase anchor.")
    display_root: str = Field(default="", description="Typed form for display.")
    outcome: str = Field(
        description="captured/auth_failed/not_found/timeout/failed/skipped_auth/transferred."
    )
    revision: str = Field(default="", description="Pinned revision when captured.")
    detail: str = Field(default="", description="Typed reason, no secrets.")


class CandidateRead(BaseModel):
    """One enumerated org repo under a profile. Snapshot plus decision state."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Owning tenant, always enforced.")
    profile_name: str = Field(description="Parent profile, immutable.")
    repo_root: str = Field(description="Canonical lowercase org/repo.")
    display_root: str = Field(default="", description="Typed form for display.")
    org: str = Field(default="", description="Bare provider login for grouping.")
    remote_id: str = Field(default="", description="Provider repo id for transfers.")
    selected: bool = Field(default=False, description="Admin decision, never mined.")
    stage: str = Field(default="known", description="Lifecycle position.")
    outcome: str = Field(default="", description="Closed outcome bucket when done.")
    detail: str = Field(default="", description="Outcome detail, never secrets.")


class OrgRunStatus(BaseModel):
    """Polled run state. Good list plus a separate failure group."""

    model_config = ConfigDict(frozen=True)

    run_id: str = Field(description="Run handle from the start act.")
    state: str = Field(description="running, done, or refused.")
    org: str = Field(default="")
    truncated: bool = Field(default=False, description="True when the provider capped the roster.")
    detail: str = Field(default="", description="Refusal reason when state is refused.")
    outcomes: list[OrgRepoOutcome] = Field(default_factory=list)
    stages: dict[str, int] = Field(
        default_factory=dict, description="Candidate stage counts for the run."
    )
    candidates: list[CandidateRead] = Field(
        default_factory=list, description="Candidate snapshot for the run's profile."
    )


class OrgEnumerateReport(BaseModel):
    """One org's inline enumeration outcome. Errors never fail the save."""

    model_config = ConfigDict(frozen=True)

    org: str = Field(description="Bare provider login enumerated.")
    known: int = Field(default=0, description="Repos seen on the provider.")
    new: int = Field(default=0, description="Rows newly recorded as known.")
    stale: int = Field(default=0, description="Rows flipped stale.")
    truncated: bool = Field(default=False, description="True when the provider capped the roster.")
    error: str = Field(default="", description="Typed reason when nothing enumerated.")


class ApplicationSaveResult(ApplicationProfile):
    """Profile save plus inline enumeration. Extra key; old readers ignore it."""

    model_config = ConfigDict(frozen=True)

    enumerated: list[OrgEnumerateReport] = Field(
        default_factory=list, description="Per-org enumeration outcomes for the save."
    )


class SelectCandidatesBody(BaseModel):
    """Flip selection. No roots means the org's rows, or all rows."""

    model_config = ConfigDict(frozen=True)

    repo_roots: list[str] | None = Field(
        default=None, description="Explicit canonical roots; null scopes by org/all."
    )
    org: str | None = Field(default=None, description="Scope selection to one org login.")
    value: bool = Field(default=True, description="True selects, false deselects.")


class SweepProgress(BaseModel):
    """Sweep counters. Totals fill at completion; per-owner progress is a later phase."""

    model_config = ConfigDict(frozen=True)

    done: int = Field(default=0, description="Tables swept so far.")
    total: int = Field(default=0, description="Tables expected; 0 while unknown.")


class SweepState(BaseModel):
    """Sweep handle on datasource reads. Absence of a run reads as idle."""

    model_config = ConfigDict(frozen=True)

    state: Literal["idle", "running", "done", "failed"] = Field(
        default="idle", description="Latest sweep state, idle when never swept."
    )
    run_id: str = Field(default="", description="Poll handle; empty when idle.")
    progress: SweepProgress = Field(default_factory=SweepProgress)
    failed_tables: int = Field(default=0, description="Unresolved per-table failures.")
    complete: bool = Field(
        default=False, description="True only when the catalog was not truncated."
    )
    truncated: bool = Field(default=False, description="True when the catalog ceiling cut results.")
    updated_at: str = Field(default="", description="ISO timestamp; empty when idle.")


class SweepRunRead(BaseModel):
    """Polled run state. Failed runs keep their reason; verified stays untouched."""

    model_config = ConfigDict(frozen=True)

    run_id: str = Field(description="Run handle from the verify act.")
    tenant_id: str = Field(description="Owning tenant, always enforced.")
    datasource_id: str = Field(description="Swept datasource.")
    state: Literal["running", "done", "failed"] = Field(description="Run state.")
    detail: str = Field(default="", description="Failure reason when state is failed.")
    progress: SweepProgress = Field(default_factory=SweepProgress)
    failed_tables: int = Field(default=0, description="Unresolved per-table failures.")
    complete: bool = Field(
        default=False, description="True only when the catalog was not truncated."
    )
    truncated: bool = Field(default=False, description="True when the catalog ceiling cut results.")
    updated_at: str = Field(default="", description="ISO timestamp of the last update.")


class DatasourceFailuresRead(BaseModel):
    """Persisted per-table failures for one datasource. Retry set, bounded."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Owning tenant, always enforced.")
    datasource_id: str = Field(description="Swept datasource.")
    counts: dict[str, int] = Field(
        default_factory=dict, description="Unresolved counts keyed by 'stage:outcome'."
    )
    failures: list[TableFailure] = Field(
        default_factory=list, description="Unresolved rows, ordered by key."
    )


class TenantDatasourceRead(BaseModel):
    """One shared datasource definition. Names only, never secrets."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Owning tenant, always enforced.")
    datasource_id: str = Field(description="Shared name repos claim.")
    dialect: str = Field(default="postgresql", description="Catalog adapter.")
    credential: str = Field(default="", description="Credential-store name, not the secret.")
    host: str = Field(default="", description="Database host; empty defers to the credential.")
    port: str = Field(default="", description="Database port; empty defers to the credential.")
    database: str = Field(default="", description="Database or service name; empty defers.")
    tcps: bool = Field(default=False, description="True when the endpoint requires TLS.")
    schemas: list[str] = Field(default_factory=list, description="Approved schemas.")
    tables: list[str] = Field(default_factory=list, description="Approved tables.")
    verified: bool = Field(default=False, description="True after a passing probe.")
    stats_polling_disabled: bool = Field(
        default=False, description="True opts out of the hourly stats poller."
    )
    sweep_state: SweepState = Field(
        default_factory=SweepState, description="Latest sweep handle; idle when never swept."
    )


class TenantDatasourceBody(BaseModel):
    """Shared write shape for defining and patching a tenant datasource.

    POST requires datasource_id; PATCH takes the id from the URL and
    ignores any id in the body. Absent fields mean "keep the default"
    on create and "leave unchanged" on patch. Secrets stay in the
    credential store, never in this shape.
    """

    model_config = ConfigDict(frozen=True)

    datasource_id: str | None = Field(
        default=None, max_length=128, description="Shared name repos claim."
    )
    dialect: str | None = Field(default=None, max_length=16)
    credential: str | None = Field(default=None, max_length=128)
    host: str | None = Field(default=None, max_length=256)
    port: str | None = Field(default=None, max_length=16)
    database: str | None = Field(default=None, max_length=256)
    tcps: bool | None = Field(default=None)
    schemas: list[str] | None = Field(default=None, description="Approved schemas.")
    tables: list[str] | None = Field(default=None, description="Approved tables.")
    stats_polling_disabled: bool | None = Field(
        default=None, description="True opts out of the hourly stats poller."
    )


class VerifyTenantDatasourceBody(BaseModel):
    """Prove one shared datasource with a bounded live read."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, max_length=128)


class DatasourceSignalRead(BaseModel):
    """Live liveness for one datasource. Advisory ordering input, never admission.

    Reasons carry the firing signals in consult order: verified leads, hot
    breaks ties. Unknown ids read unsigned with empty reasons, never an error.
    """

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(description="Shared name repos claim.")
    verified: bool = Field(default=False, description="Probe-proven connection.")
    hot: bool = Field(default=False, description="Folded activity says write-hot.")
    reasons: list[str] = Field(
        default_factory=list, description="Firing signals: verified leads, hot follows."
    )


class DatasourceSignalsReport(BaseModel):
    """Tenant liveness over the shared knowledge base. Members read."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Owning tenant, always enforced.")
    signals: list[DatasourceSignalRead] = Field(default_factory=list)


class SampleResult(BaseModel):
    """One on-demand sample-now outcome. The closed decision vocabulary, verbatim.

    sampled means counts folded this call; skipped:<reason> names the
    enrollment rule that excluded the target (no-snapshot means verify first,
    the sweep writes the snapshot); failed:auth means confirmed auth-death
    (the flag was un-verified); failed:reflect and failed:tick are transient
    faults that never flip the flag.
    """

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Owning tenant, always enforced.")
    datasource_id: str = Field(description="Sampled datasource.")
    decision: str = Field(
        description="Closed decision: sampled, skipped:<reason>, or failed:<reason>."
    )
    samples: int = Field(default=0, ge=0, description="Tables folded this call.")


class TenantDatasourceConnectionRead(BaseModel):
    """Non-secret connection metadata parsed from the stored DSN.

    Host, port, and database/service name are operator-visible by decision.
    Username and password never leave the credential store: this shape has
    no fields for them, so no response can leak them.
    """

    model_config = ConfigDict(frozen=True)

    host: str = Field(description="Database host from the stored secret.")
    port: str = Field(description="Database port from the stored secret.")
    database: str = Field(description="Database or service name from the stored secret.")
    tcps: bool = Field(default=False, description="True when the stored DSN uses TCPS.")


class ProcessBody(BaseModel):
    """Start the chained run. No roots means all selected rows."""

    model_config = ConfigDict(frozen=True)

    repo_roots: list[str] | None = Field(
        default=None, description="Explicit canonical roots; null processes selection."
    )


class GrantMembershipBody(BaseModel):
    """Record one membership grant. Reason is required, never defaulted."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Target tenant.")
    user_id: str = Field(min_length=1, description="Member user.")
    is_admin: MembershipRole = Field(
        default=MembershipRole.MEMBER, description="Closed role vocabulary."
    )
    is_default: bool = Field(default=False, description="Move default when true.")
    granted_by: str = Field(
        min_length=1, description="Granting id: admin user or operator. Must match the session."
    )
    reason: str = Field(min_length=1, description="Why, required on every grant.")


class RevokeMembershipBody(BaseModel):
    """Stamp one revocation. Idempotent; absent rows report revoked=false."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Target tenant.")
    user_id: str = Field(min_length=1, description="Member user.")
    revoked_by: str = Field(
        min_length=1, description="Revoking id: admin user or operator. Must match the session."
    )


class PatchTenantBody(BaseModel):
    """Update tenant profile. Id and owning operator never change."""

    model_config = ConfigDict(frozen=True)

    display_name: str | None = Field(default=None, max_length=256)
    contact: str | None = Field(default=None, max_length=256)


class PatchUserBody(BaseModel):
    """Update user profile. Id and owning operator never change."""

    model_config = ConfigDict(frozen=True)

    display_name: str | None = Field(default=None, max_length=256)
    contact: str | None = Field(default=None, max_length=256)


class PatchOperatorBody(BaseModel):
    """Update operator profile. Prefix is immutable; SSO pair enables or disables."""

    model_config = ConfigDict(frozen=True)

    display_name: str | None = Field(default=None, max_length=256)
    contact: str | None = Field(default=None, max_length=256)
    tenant_prefix: str | None = Field(
        default=None, description="Rejected when differing; prefixes never change."
    )
    sso_kind: SsoKind | None = Field(default=None, description="Null clears SSO config.")
    sso_issuer: str | None = Field(default=None, max_length=512)
    sso_client_id: str | None = Field(default=None, max_length=256)
    sso_tenant_hint: str | None = Field(default=None, max_length=128)
    external_subject: str | None = Field(default=None, max_length=256)
    external_issuer: str | None = Field(default=None, max_length=512)
    disable_sso: bool = Field(
        default=False,
        description="Clear the SSO mechanism. Rejected with other SSO fields.",
    )


class SetOperatorSecretBody(BaseModel):
    """Store one operator secret. Write-only; never returned or logged."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, max_length=128)
    plaintext: str = Field(min_length=1, max_length=4096)


class ResolveSessionBody(BaseModel):
    """Resolve one session. Empty tenant_id resolves the user's default."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, description="Acting user.")
    tenant_id: str = Field(default="", description="Session tenant; empty means default.")


class OperatorUserDetail(BaseModel):
    """One user with its role-tenant pairs. What the hierarchy view returns."""

    model_config = ConfigDict(frozen=True)

    user: OperatorUser = Field(description="Identity row.")
    memberships: list[Membership] = Field(
        default_factory=list, description="Role-tenant pairs, revoked included."
    )


class OperatorDetail(BaseModel):
    """One operator with its tenants and users. Single UI bootstrap call."""

    model_config = ConfigDict(frozen=True)

    operator: Operator = Field(description="Operator record.")
    tenants: list[Tenant] = Field(default_factory=list, description="Existing tenants.")
    users: list[OperatorUserDetail] = Field(
        default_factory=list, description="Users with their role-tenant pairs."
    )


__all__ = [
    "CaptureInventoryBody",
    "CreateApplicationBody",
    "CredentialSummary",
    "CreateTenantBody",
    "CreateUserBody",
    "DatasourceSignalRead",
    "DatasourceSignalsReport",
    "EnsureOperatorBody",
    "GrantMembershipBody",
    "InventoryOrg",
    "InventoryRepo",
    "InventoryResult",
    "KeyTableEntry",
    "KeyTablesBody",
    "KeyTablesReport",
    "OperatorDetail",
    "OperatorUserDetail",
    "OrgCaptureBody",
    "OrgRepoOutcome",
    "OrgRunStatus",
    "CaptureRepoBody",
    "AdoptBody",
    "AdoptBlock",
    "AdoptReport",
    "PatchApplicationBody",
    "PatchRepoBody",
    "PatchTenantBody",
    "PatchUserBody",
    "ScanRepoBody",
    "ScanReport",
    "ServiceNameProposal",
    "SubmitCredentialBody",
    "ResolveSessionBody",
    "RevokeMembershipBody",
    "RecomputeReport",
    "SampleResult",
]
