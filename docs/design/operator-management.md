# Design: Operator management — Operator, User, Tenant, ApplicationProfile

Status: draft for discussion. Nothing here is approved for build. This document specifies the operator-management slice (identity, membership, tenant and application onboarding, credential storage) and records its impacts on existing components. Source-code changes are explicitly out of scope for this document's creation; it is design only.

## Context

The project has tenant profiles (`TenantProfile` in C11: tenant scope, subjects, exclusions, frozen vocabulary, revision, lifecycle), intake framing with vocabulary derivation (`derive_checkout_terms` proposes, a human approves or it dies), per-repo registry capture (`onboard_repository`, curated identity plus mined connections), and an operator-pinned checkout reader. What does not exist: the operator entity itself, users, tenant membership, tenant creation, application-level records linking repos to scopes, encrypted credential storage, or any GitHub access. Investigations pin nothing today and carry no user; HITL routing has no identity to resolve.

Conventions inherited unchanged: frozen Pydantic `*Request` in / `*Result` out (never shared), `runtime_checkable` ports, one `AsyncEngine` per process per database with sessions checked out by repositories, transactional outbox with idempotency keys, decorators (`@traced`, `@timed`, `@tenant_scoped`, `@retry_typed`, `@quota_guarded`, `@redacted`, `@budgeted`) at every port boundary, RLS with `tenant_id` asserted in every repository predicate, `SecretStr` for all secret values, and the IAP threshold buckets (0.4/0.7) where confidence is involved.

## References

- [Component build map](../architecture/component-build-map.md) — C11 owns profiles/grants/probes/dispatch/advisory on the metadata chain; C08 owns intake framing; C01 orchestrates through ports; no cross-DB joins.
- [Repo guiding agent](repo-guiding-agent.md) — curated registry shape (`summary`, `responsibilities`, `workflows`), prompt budgets, and the `UNRESOLVED` doctrine reused below for subject resolvability.
- [C01 agentic investigation draft](orchestration-agentic-investigation-draft.md) — D1–D13, LEARN step, C09 prerequisite, HITL modalities, absence paths; this document feeds it identity and scope primitives.
- [C08 vocabulary derivation](c08-vocabulary-derivation.md) — proposal flow this design extends with revision-linked diffs.
- [C08 batch intake](c08-batch-intake.md) — envelope ordering and replay semantics this design mirrors for membership and onboarding acts.

No `docs/dev/architecture.md` exists in the project; the architecture source of truth is `docs/architecture/` (ADRs plus component-build-map).

## Goals / Non-Goals

**Goals:**

- Operator, user, tenant, membership, and default-tenant semantics with session-tenant resolution.
- Tenant creation as a single recorded root act; empty tenants fail intake closed with `no-profile`.
- Tenant-admin-owned application profiles linking repos, services, and systems, with GitHub token intake plus credential verification probe as step one.
- Encrypted tenant credential storage as a permanent foundation `SecretStore`, usable by any component.
- Operator-record lifecycle gating profile activation; human-only approval; warn-only grant gaps.
- Latest-only profile storage with content-hash revisions, append-only change records, investigation run-pinning of profile revision.
- Full persistence layer: new metadata-chain tables, RLS, migration order, offline SQL coverage.

**Non-Goals:**

- Investigation loop changes (C01/C02 consume these primitives; designed separately).
- Chat session transport and message-sink channel choice (phase the sink, script first).
- Webhooks, PR/commit ingestion, write operations against GitHub, token rotation automation.
- Band calibration (post-development, pre-release testing) and sink-channel selection.
- Any behavior gated on a single tenant's data leaking across tenants — cross-tenant reads stay impossible, including for the operator except through individually recorded tenant-scoped acts.

## Decisions

### D1: Operator is the representative entity; tenants are its groups

**Decision:** The operator (`operator` record: id, display name, contact) owns one or more tenants. A tenant (`tenant` record: `tenant_id` natural key, display name, status) is the group under which profiles are created and runs execute. `tenant_id` is `{operator-prefix}-{entered}`: the operator's prefix (e.g. `Apple-`) plus whatever is entered at tenant creation. The prefix gives cross-tenant consistency for free; matching is exact on the stored string and the UI confirms the final id with the user before creation. Every tenant-scoped row in every chain keeps its existing `tenant_id` predicate; nothing in the schema changes shape, only new tables reference it.

```python
# src/inquest/operator/model.py
from pydantic import BaseModel, ConfigDict, Field


class Operator(BaseModel):
    """The representative entity. Owns tenants; acts through recorded sessions."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, description="Stable operator identity.")
    display_name: str = Field(default="", description="Human-readable name.")
    contact: str = Field(default="", description="Operator contact channel.")


class Tenant(BaseModel):
    """One group under the operator. Profiles and runs hang here."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Natural key, immutable.")
    display_name: str = Field(default="", description="Human-readable name.")
    status: str = Field(default="active", description="active or archived.")
```

**Alternative considered:** Tenant as top-level with no operator record. Rejected — the superuser fallback, cross-tenant audit, and tenant creation itself need an accountable entity above tenants; without it, root acts are unattributable.

---

### D2: Users, memberships, default tenant, session tenant

**Decision:** Users exist under the operator and act only through tenant memberships. Membership is a granted row (granter, tenant, admin flag, default flag, reason — reason required). Each user holds exactly one default tenant. Session creation resolves exactly one tenant (explicitly chosen or the default); no tenant means no session, no writes, ever. Mid-session tenant switching is a new session, never a mutation.

```python
# src/inquest/operator/model.py
from datetime import datetime
from enum import StrEnum


class MembershipRole(StrEnum):
    """Closed role vocabulary. No other strings are valid."""

    MEMBER = "member"
    ADMIN = "admin"


class Membership(BaseModel):
    """One user's standing in one tenant. Granted, never implicit (except operator)."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Target tenant.")
    user_id: str = Field(min_length=1, description="Member user.")
    is_admin: MembershipRole = Field(
        default=MembershipRole.MEMBER, description="Closed role vocabulary."
    )
    is_default: bool = Field(default=False, description="Exactly one per user.")
    granted_by: str = Field(min_length=1, description="Granting user id.")
    reason: str = Field(min_length=1, description="Why, required on every grant.")
    revoked_at: datetime | None = Field(
        default=None, description="UTC revocation time; None means active."
    )
```

**Alternative considered:** Role claims on the session token instead of membership rows. Rejected — claims can't express grant history, revocation, or default-tenant rules, and review queues need rows, not token archaeology.

---

### D3: Tenant admin and operator root administer; scope firewall between them

**Decision:** Tenant admins (admin flag on their membership) and the operator root can both create users and grant/revoke memberships. Admin power is confined to its own tenant — acts outside it fail closed. Root acts in any tenant; every root act records actor, target tenant, and reason. Creation implies first membership (admin-created users are born members of that tenant; root-created users get specified memberships, exactly one default).

**Alternative considered:** Admin-only administration with root break-glass. Rejected — break-glass procedures rot untested; root's standing power with full recording is auditable every day, including in empty tenants.

---

### D4: Active iff memberships exist; operator holds automatic membership everywhere

**Decision:** A user's active standing derives entirely from non-revoked membership count: last membership revoked (or tenant archived) moves the user to `suspended`; a new grant auto-reactivates. No separate suspend/reactivate actions exist, so neither can be skipped. Revocation sets `revoked_at` (UTC) on the row instead of deleting it, so history stays readable. Grants serialize per user (same outbox-key discipline as intake: one writer at a time per user id), which closes the exactly-one-default race without dialect-specific partial indexes. The operator holds automatic structural membership in every tenant (not a grant row, not revocable, not counted toward any user's standing), so no tenant is ever unmanageable and no special superuser capacity flag is needed for routine root acts. Grant reasons are required — the reason field is the only audit signal on silent returns.

```python
# src/inquest/operator/model.py
from enum import StrEnum


class StandingStatus(StrEnum):
    """Closed standing vocabulary. Derived, never stored."""

    ACTIVE = "active"
    SUSPENDED = "suspended"


class UserStanding(BaseModel):
    """Derived standing. Computed from non-revoked memberships, never stored as intent."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, description="Subject user.")
    memberships: int = Field(ge=0, description="Current non-revoked membership count.")
    status: StandingStatus = Field(description="active when memberships > 0 else suspended.")


def derive_standing(memberships: list[Membership]) -> UserStanding:
    """Standing from live rows. Revoked rows count for audit, never for access."""
    user_id = memberships[0].user_id if memberships else ""
    live = [m for m in memberships if m.revoked_at is None]
    return UserStanding(
        user_id=user_id,
        memberships=len(live),
        status=StandingStatus.ACTIVE if live else StandingStatus.SUSPENDED,
    )
```

**Alternative considered:** Explicit suspend/reactivate actions. Rejected — two extra actions that duplicate what the membership count already says, each a chance to forget, bypass, or desynchronize.

---

### D5: Tenant creation is a single recorded root act

**Decision:** Operator root creates tenants directly — no request process, no approval flow, no pending state. The act records actor, tenant id, and reason. The id is formed as `{operator-prefix}-{entered}` at creation time and confirmed with the user in the UI before the act commits. Spelling is final at commit: a misspelled id can never be corrected, renamed, or aliased. The only remedy is creating a new tenant correctly and onboarding it again from scratch; the misspelled tenant is archived (never deleted, never reused).

Archival semantics (review A2): archiving is blocked while non-terminal runs exist for the tenant — the act fails closed naming the open runs, and proceeds only when every run is terminal. Once archived: no new sessions (session creation fails closed, so nothing new starts), grants and probes go inert but readable (history, not authority), profiles stay pinned-readable for old runs, memberships read as lapsed (users with no other membership suspend per D4). Archival is terminal and auditable like everything else; nothing about the tenant is deleted. Creation yields a bare tenant: no profiles, no grants, no users except the operator's automatic membership. Intake against a profile-less tenant fails closed with `no-profile`.

**Alternative considered:** Tenant creation through the operator-record lifecycle. Rejected — records govern profile scope, not tenant existence; adding ceremony to creation buys review theater on an act whose blast radius is an empty tenant.

---

### D6: Application profiles owned by tenant admins

**Decision:** `ApplicationProfile` is the app-side onboarding record: name (unique per tenant, immutable), repos (each resolving to a `RepositoryDetails` row), asserted services/systems, owner team plus contact, content-hash revision, `DRAFT → ACTIVE → SUSPENDED/ARCHIVED` lifecycle mirroring profiles. Tenant admins author them; app teams contribute input as evidence on the operator record. Root *may* author (member of every tenant) but that reads in review as exceptional. Tenant profiles reference applications by name; subjects become `{application, system}` instead of bare datasource pairs; shared platform components are onboarded per using tenant with the duplication explicit.

```python
# src/inquest/operator/model.py
class ApplicationProfile(BaseModel):
    """One onboarded application. The unit operators think in."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    name: str = Field(min_length=1, description="Unique per tenant, immutable.")
    repos: tuple[str, ...] = Field(default=(), description="repo_roots with RegistryDetails rows.")
    services: tuple[str, ...] = Field(default=(), description="Asserted, subset of repo union.")
    systems: tuple[dict[str, str], ...] = Field(default=(), description="datasource+system pairs.")
    owner_team: str = Field(default="", description="Accountable team.")
    contact: str = Field(default="", description="Human channel; HITL fallback link.")
    revision: str = Field(default="", description="Content hash, system-minted.")
    status: str = Field(default="draft", description="draft, active, suspended, archived.")
```

Validation rules: every `repo_root` resolves (fail closed on invention); asserted services ⊆ union of repo services; owner team plus contact required at review (feeds the HITL contact chain: run user → tenant contact → application owner); overlap with sibling applications warns with both sides named.

Subject shape resolution (review A1): `SubjectRef` gains one optional field, `application: str | None = None` — a profile subject may name its application, but bare datasource/system subjects keep working with `application` empty (legacy scope, still valid). New profiles should set it; validation warns when a subject's system is served by an onboarded application the subject doesn't name. This is additive and backward compatible: existing rows read unchanged, C08 vocabulary grounding treats empty-application subjects exactly as today, and the application link strengthens from advisory to enforced only by explicit later decision, never by drift.

**Alternative considered:** A separate application-owner role. Rejected — one accountable role per tenant; app teams participate as evidence contributors. A distinct role adds identity machinery for an authorship distinction the operator record already captures.

---

### D7: GitHub token plus verification probe is application onboarding step one

**Decision:** Application onboarding starts with token intake (`SecretStr`, never stored raw, never logged) followed by a `credential`-kind probe: token validity, read-only scope sufficiency (write scopes never required, GET-only adapter makes writes unrepresentable), visible org set recorded as names. Then enumeration — explicit orgs/repos (invisible ones itemized as misses) or discover-all (paginated, capped, truncation counted) — producing a candidate repo list on the operator record. Human selection feeds per-repo `onboard_repository` capture; nothing auto-onboards.

**Alternative considered:** Session-held tokens with no persistence. Rejected by owner decision — tokens encrypt into the store (D8) so re-probe and maintenance work without re-presentation.

---

### D8: Encrypted tenant credentials as a permanent foundation store

**Decision:** `DbSecretStore` implements the existing `SecretStore` protocol over a new `tenant_credential` metadata-chain table (envelope-encrypted via the `cryptography` package, per-profile data keys stored alongside profiles, ciphertext plus metadata only, plaintext in memory alone). It is permanent shared capability, not interim: future vault/KMS stores join the `INQUEST_SECRETS_*` chain by precedence; nothing migrates, nothing retires. Rotation marks superseded rows `revoked` (never deleted — provenance may reference key ids); revocation fails new uses closed while in-flight uses finish; every rotation/revocation records actor, session tenant, timestamp, and reason.

```python
# src/inquest/foundation/secrets/core/db_store.py
class DbSecretStore:
    """Database-backed SecretStore. Envelope-encrypted values, tenant-scoped rows."""

    name = "db"

    def fetch(self, ref: SecretRef) -> SecretStr | None:
        """Return the secret or None when absent. Never logs values."""
        ...
```

`SecretRef` carries the tenant (`tenant_id` required alongside name) so the D11 port contract applies to the secrets store like every other port: the implementation rejects a ref whose tenant differs from the session tenant before touching rows, and the repository predicate plus RLS assert it again. The highest-value target gets no exemption from the rule.

**Alternative considered:** Vault-only from day one. Rejected — operator-managed secrets with complete local audit cover air-gapped estates and review-everything tenants, and the GitHub flow needs storage before any vault integration exists.

### D8a: Database passwords ride OpenBao; the envelope refuses them

**Decision:** Database credentials (DSNs) never enter the PG envelope. Intake (`POST …/credentials` with `provider: "db"`) carries the DSN in `token`, the edge parses a closed scheme vocabulary (`postgresql+asyncpg`, `oracle+oracledb`), and a bounded `SELECT 1` probe (`run_database_probe`, 10s) must PASS before anything is stored — a refused probe leaves no row, and a failed re-submit keeps the previous secret (verify-before-overwrite is the rotation rule). On PASS, `BaoCredentialStore` writes the DSN to OpenBao KV v2 at `tenant/{tenant_id}/datasource/{name}` and stores only the sealed KV path in the `tenant_credential` row (`provider: "db"`); reads resolve pointer-then-secret, revocation deletes the PG row first (reads stop) then best-effort destroys the Bao version. `DbCredentialStore.put` raises `DatabaseBackendMissingError` for `provider == "db"` and `supports_provider("db")` is false without the router, so a missing/unconfigured Bao fails closed with 503 before any probe attempt. GitHub tokens keep the envelope path unchanged; `propose` needs no changes (already router-aware). `verify` is a deliberate test connection: it runs the shared SELECT 1 probe over a direct, throwaway engine — no pooled checkout, no snapshot read or write — and only a PASS flips the flag. TCPS listeners are expressed in the DSN (`?protocol=tcps`); the server translates them into a real Easy Connect Plus descriptor because the SQLAlchemy oracle dialect hard-codes PROTOCOL=TCP. Definitions share one write shape (`TenantDatasourceBody`, all-optional: POST requires the id, PATCH takes it from the URL and ignores any body id). The Edit form reads non-secret connection metadata from `GET …/datasources/{id}/connection`, which parses the stored DSN into host/port/database-or-service plus the TCPS flag only — username and password have no fields in that shape, so no response can leak them; saving with user+password typed rotates the secret under the same credential name, saving without them keeps it.

---

### D9: Operator-record lifecycle gates profile activation

**Decision:** `requested → validating → proving → in_review → active`, with `returned` loops and terminal `archived`. Machine validates (shape, self-contradiction fail-closed; cross-profile overlap and grant gaps warn-only with both sides named) and proves (probes answer, vocabulary snapshot builds); only a member user under the target tenant's session approves. Activation mints the content-hash revision. No path skips human review; no auto-activation exists.

```python
# src/inquest/operator/onboarding.py
_RECORD_EDGES: dict[str, frozenset[str]] = {
    "requested": frozenset({"validating", "archived"}),
    "validating": frozenset({"proving", "returned", "archived"}),
    "proving": frozenset({"in_review", "returned", "archived"}),
    "in_review": frozenset({"active", "returned", "archived"}),
    "returned": frozenset({"validating", "archived"}),
    "active": frozenset({"archived"}),
    "archived": frozenset(),
}


def transition_record(state: str, to_status: str) -> str:
    """Move one operator record along a legal edge. Anything else fails closed."""
    if to_status not in _RECORD_EDGES.get(state, frozenset()):
        raise ValueError(f"illegal record transition: {state} -> {to_status}")
    return to_status
```

**Alternative considered:** Auto-activation on green checks. Rejected — checks verify shape and liveness, never intent; promoting scope without a human is exactly the failure this process exists to prevent.

---

### D10: Latest-only storage, append-only change records, run pinning

**Decision:** Stores hold the latest revision per name; revision is a system-minted content hash, never operator-supplied. Every mutation appends a change record (field, old digest → new digest, operator record ref, actor `(user, session tenant)`). Investigations pin `profile name + revision` at run start — mid-run edits never shift live scope. Vocabulary derivation diffs become proposals linked to revisions. Staleness is detected by re-derivation comparison, probe freshness, and review-cadence dates — never by age alone, never involving a run.

```python
# src/inquest/operator/onboarding.py
def mint_revision(canonical: str) -> str:
    """Content hash of the normalized shape. Operators never supply this."""
    import hashlib

    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
```

**Alternative considered:** Full row-version history. Rejected by owner decision — history lives in operator records plus run pins; row versions would resurrect shapes nobody approved to current.

### D11: Every tenant row is reachable only through that tenant's session

**Decision:** Access rule, no exceptions: a row bearing `tenant_id = T` is readable or writable only by (a) a user session whose session tenant is T with an active T-membership, or (b) an operator session scoped to T. There is no cross-tenant read path — not for review queues, not for admins of other tenants, not for analytics. Aggregation across tenants happens outside the system (exports per tenant, joined by the operator's own tooling), never inside a session. Even the operator root opens one tenant session at a time; switching tenants is a new session, and each act records its session tenant.

Enforcement is four layers deep, so no single layer's failure leaks:

1. **Session gate** — `@tenant_scoped` plus membership lookup before any I/O; missing session, non-member, or suspended user fails closed with distinct reasons (`no-session`, `not-a-member`, `suspended`). Operator sessions pass the same gate via automatic membership — the gate never special-cases root. Rollout note (review A6): extending the shared decorator is a cross-cutting migration, not a new-component change — existing C11/C08/C04 suites get membership fixtures and re-green first, the decorator flips only after, and the old behavior is never broken mid-tree since the lookup is additive (absent membership store reads as deny, same as today).
2. **Port contracts** — every port method takes an explicit `tenant_id`; implementations reject a mismatch between the argument and the session tenant (`TenantMismatch`), so a confused caller cannot smuggle another tenant's id past the gate.
3. **Repository predicates** — `tenant_id ==` on every row access, asserted (the existing convention, extended to every new table without exception).
4. **Row-level security** — Postgres policy per table (`tenant_id = current_setting('app.tenant_id')`), created in the same migration as the table and asserted in the offline SQL round-trip test. A bug that drops layers 1–3 still hits the database wall.

Reviews that need a cross-tenant view (e.g. "all my tenants' pending records") are served as N per-tenant queries under N sessions, merged by the caller — the system never runs the merged query itself.

```python
# src/inquest/operator/services.py
def check_session_access(session_tenant: str, row_tenant: str, membership_live: bool) -> None:
    """Layer-1-and-2 gate in one place. Anything else fails closed with its reason."""
    if not session_tenant:
        raise TenantMissing("no session tenant")
    if not membership_live:
        raise TenantForbidden("not-a-member")
    if row_tenant != session_tenant:
        raise TenantMismatch("cross-tenant access refused")
```

**Alternative considered:** A privileged read path for the operator across tenants in one session. Rejected — it creates exactly the confused-deputy channel the four layers exist to close, and per-tenant sessions plus outside merge cover every legitimate review need.

### D12: Local and single sign-on — both, configured per operator

**Decision:** The system supports both local auth and external single sign-on. SSO is configured **per operator, on the operator row** — kind (`entra | google | generic`), issuer, client id, tenant hint — never as global environment. There is no global fallback: an operator without SSO configuration has no SSO, and every SSO endpoint fails closed for it. Either door mints the identical session shape, and every existing gate (membership, tenant scoping, audit) applies unchanged downstream regardless of how the identity authenticated. The OIDC protocol mechanics (authorization URL, code exchange, JWKS validation) stay in code, parameterized by the stored config; operators supply *where and as whom*, the platform owns *how*.

```python
# operator row SSO columns (migration 0010); client secret lives apart (below)
sso_kind: str | None       # entra | google | generic; null = SSO unconfigured
sso_issuer: str             # per-kind validated (google fixed, generic https-required)
sso_client_id: str
sso_tenant_hint: str        # entra only; defaults to "common"
```
```

**Local users:** operator-created (admin or root, same membership flow as every other user — creation implies first membership). Local credentials are stored as salted hashes only — never plaintext, never reversible, never logged — with rotation and lockout handled as account operations on the user row, not as a separate subsystem. A local login with no membership fails closed as `not-a-member`, identical to SSO.

**SSO users:** redirect to the provider → authorization-code callback → validate ID token (issuer, audience, expiry, signature against provider JWKS) → resolve or create the `inquest_user` row keyed by the provider's stable subject (`oid` claim for Entra — never email, which is reassignable) → require an active membership in the session tenant (SSO authenticates *who*, membership authorizes *where*; a valid login with no membership fails closed as `not-a-member`) → mint the session with the default-or-chosen tenant rule. No session, no writes — unchanged.

Client secret (when the confidential-client flow is used) lives in the secrets chain like any other credential (`SecretStr`, never logged, `DbSecretStore`-compatible ref); the login and callback handlers are edge surfaces that validate-and-delegate like every other route. Token/session refresh, on either path, re-validates membership before issuing — a user suspended since login gets no new session.

**Alternative considered:** SSO-only with no local users. Rejected by owner decision — estates without an identity provider (air-gapped, early onboarding before Entra is wired) must still operate; local auth is owned explicitly with the guardrails above rather than left as an undocumented back door. Scripted/test sessions remain for tests only and never reach production paths.

---

### D13: Dual doors per identity, cutover control on the row

**Decision:** Every identity — each user *and the operator root* — may hold a local password hash, an SSO attestation, or both, each toggled independently. A local login and an SSO login offer the same choice every time; failures stay generic (`invalid_credentials` regardless of which half is wrong or missing), and there is deliberately no "which doors does this id have" endpoint — that would be a user-enumeration oracle. The cutover control (`local_disabled`, default false) lives on the identity row, never on the tenant: login precedes tenant selection, so a tenant-scoped flag would be unenforceable at login time and incoherent for users holding memberships in several tenants. Setting the flag is an admin/root act; clearing a hash (hard-off to SSO-only) is a separate explicit act; self-linking SSO while holding a valid session is allowed, self re-enabling local is not. The operator root follows the same matrix: password seeded at signup and rotatable, SSO bound later via profile update, either door cut independently — with one extra guard (D14): the root may never disable its last active door, since a locked-out root has no superior to appeal to.

Credential columns live on `inquest_user` (`password_salt`, `password_hash`, `failed_attempts`, `locked_until`, `local_disabled`): repositories map everything *except* the hash into the domain, and hash access goes through a dedicated credential port so user reads can never leak it. Scrypt from the standard library (no new dependency); constant-time compare; unknown-user, wrong-password, and missing-credential failures share one error; lockout and tenant-cutover states keep distinct reasons.

**Alternative considered:** A tenant-level `local_auth_allowed` flag. Rejected — login resolves *who* before *where*, so per-tenant policy dangles between login and use for multi-tenant users. Cutover is a bulk act over user rows instead (one recorded act, per-user rows), which keeps a single source of truth.

---

### D14: Signup, signin, scopes, and tenant selection flows

**Decision:** Bootstrap is root-only and tenantless. `POST /bff/signup` (valid only while the operator table is empty; 409s afterwards) takes `{operator{id, display_name, contact, tenant_prefix}, password}` and creates exactly two things: the operator row and its root credential — then signs the root straight into an **operator-scoped session**. No tenant, no admin, no partial-estate risk because there is nothing partial to create. An operator with zero tenants is fully active: tenant and user management are control-plane acts on operator scope.

Sessions come in two scopes. **Operator scope** (control plane: `/v1/operator/*`) carries the operator id and no tenant; only root sessions exist at this scope. **Tenant scope** (data plane: everything carrying a `tenant_id`, plus the gateway) carries exactly one tenant, as before. `require_operator` accepts both scopes; `require_tenant` rejects operator scope fail-closed. `GET /bff/session` reports `scope` plus a nullable `tenant_id`.

Signin (`POST /bff/signin` local, OIDC code flow for SSO) branches on live memberships: zero → `not-a-member`; exactly one → tenant session cookie immediately; several → a short-lived pre-auth ticket cookie plus `200 {select_tenant: true, tenants: [...]}` (display name, role, and `is_default` per tenant), exchanged at the unified `POST /bff/session/tenant` (accepts a valid session for switching, a valid ticket for first login, *or an operator-scoped root session scoping down into one of its tenants* — one endpoint, one error table). Root signin with zero tenants mints an operator-scoped session instead of failing. Throttle signin/signup with the existing limiter; log who/door/tenant on every attempt, never secrets.

SSO follows the same decoupled shape. The IdP subject binds to the **operator row** for root (nullable pair, unique) or to the user row for members. Callback order: exchange/validate → operator binding match → operator-scoped root session; else user lookup/JIT → membership branching as today; empty estate → signup-claims ticket → operator-only SSO signup submit (IdP details for a pure-SSO bootstrap ride the signed OAuth state and are persisted at callback — configuration travels with the flow, never from globals). SSO is purely additive and late: a local-only bootstrap works with zero SSO fields anywhere; the operator adds kind/issuer/client/secret plus the binding later via profile update, and until the mechanism is configured every SSO endpoint fails closed (`sso_not_configured`). Disabling the root's last active door — local off/cleared while SSO unbound/unconfigured — is refused with 409. Secrets rotate through their own write-only endpoints (profile bodies are debug-logged; secrets must never hit logs), and a stored secret survives kind/issuer changes (rotation stays an explicit act — availability over tidiness, see session log).

**Alternative considered:** Separate ticket-exchange and session-switch endpoints. Rejected — one path segment apart with different credentials, the UI would call the wrong one. Unification costs a credential-OR check and removes the class.

**Alternative considered:** Atomic three-part signup (operator + first tenant + admin in one call). Rejected — it forces tenant/admin existence at bootstrap, which recreates the tenantless lockout (no tenants → no session → no way to create the first tenant) and contradicts the decoupled lifecycle. One bootstrap path, no dual semantics.

---

### D15: Enforcement and the validation contract

**Decision:** Every `/v1/*` route except `/healthz` requires a session cookie; the control plane (`/v1/operator/*`, except signup) additionally requires operator scope or a same-operator tenant session, while bodies carrying `tenant_id` are cross-checked against the session tenant (`check_row_tenant`) and operator-nested routes against the session user's operator (`check_row_operator`). The BFF lives in the backend repo (`/bff/*` next to edge) so secrets, sessions, and gates stay in Python under one contract. `GET /bff/status → {operator_exists, sso_enabled, local_enabled, operators: [{id, display_name}]}` drives the landing page (signup vs signin, SSO button visibility from *any-operator* mechanism completeness, IdP routing from the directory). `POST /bff/session/tenant` stays reachable without a session cookie — it accepts a valid session for switching, a valid pre-auth ticket for first login, or an operator-scoped root session scoping down, and 401s otherwise, so the middleware must let chooser traffic reach its own checks. Field validation rules are published once (see table) and enforced server-side with field-named errors; the UI mirrors them client-side.

| Field | Rule | Server error |
| ----- | ---- | ------------ |
| `user_id`, operator `id` | 1–128 chars, letters/digits/`-`/`_`/`.` | field-named 400 |
| password | min 12 chars | field-named 400 |
| tenant `entered` | 1–128 chars, non-blank after strip | field-named 400 |
| `tenant_prefix` | 1–64 chars, non-blank, immutable after ensure | field-named 400 |
| `reason`, `granted_by` | non-empty | field-named 400 (`reason`) / authz 403 || `is_admin` | `member` or `admin` only | field-named 400 |
| `user_id` vs operator `id` | user must not equal its own operator id (would inherit root grants) | field-named 400 |
| SSO pair (`subject` + `issuer`) | both or neither; on users, pair must not be taken or shadow the operator binding | half-pair 400 / taken 409 |
| SSO `kind` | `entra \| google \| generic`; per-kind issuer rules; half-config rejected | field-named 400 |
| PATCH operator | root only; differing `tenant_prefix` rejected; unbinding/disabling the last root door refused | 403 / 400 / 409 |
| PATCH tenant / PATCH user | that operator's root only; id and owner immutable; foreign rows read as unknown | 403 / 404 |
| root signin | always mints operator scope; tenants entered explicitly from the console | 200 |
| `POST /bff/session/operator` | root steps out of a tenant back to console scope; members refused | 403 |
| `POST …/tenants/{id}/applications` | tenant admins and root onboard apps (names non-blank); members read-only | 403 / 404 |
| registry validation | deferred: no resolver wired in prod, so profiles store as `draft` without repo cross-check | — |
| `POST …/tenants/{id}/credentials` | tenant admins and root store provider tokens (verify-before-store, secret never echoes) | 400 / 403 |
| `POST …/tenants/{id}/inventory` | live org → repo enumeration off a stored token; stateless, truncation flagged | 404 / 502 |
| `PATCH …/applications/{name}` | content edits (repos, services, token link, status in vocabulary); name/tenant immutable; links fail fast | 400 / 403 / 404 |
| `POST …/repos/capture` | shallow clone for evidence, then curated registry row with pinned revision | 400 / 403 / 404 / 502 / 504 |
| `POST …/repos/scan` | read-only checkout scan: languages, datasource kinds, calls, tables; proposes datasources and owns | 403 / 404 |
| `GET …/repos` + `PATCH …/repos/{root}` | captured list for admins; apply curated services, datasources, owns, summary | 403 / 404 |
| `POST …/applications/{name}/validate` | org entries expand live via the profile credential; captured members verify, rest warn, invented roots fail | 403 / 404 |
| repo entry shapes | full URLs, scp remotes, and bare org/repo all compare canonical; display keeps the typed form | — |
| service-name mining | manifests and spring config propose names with evidence; checkout slug is the labeled fallback; Adopt writes them to the row | — |
| profile ↔ token link | profiles name their provider credential; rotation = re-store same name (profile untouched) or point at a new name | — |
| `GET /bff/signin/sso` | `operator_id` required; operator SSO must be mechanism-complete | 400 |
| `GET /bff/session/choices` | valid pre-auth ticket only; lists its tenants for the chooser page | 401 |

**Alternative considered:** An auth bypass flag for dev/tests. Rejected — the repo forbids env-switched behavior; dev and tests use the same signup→cookie flow as production (the `TestClient` jar carries cookies automatically).

## Data Storage

New metadata-chain tables (RLS tenant isolation, `tenant_id` asserted in every repository predicate, outbox-compatible idempotency keys on mutations):

- `operator` — id, display name, contact, `tenant_prefix` (immutable, stamped into every tenant id). SSO columns: `sso_kind` (null = unconfigured), `sso_issuer`, `sso_client_id`, `sso_tenant_hint`, bound root `external_subject`/`external_issuer` (unique pair). Local credential columns as on users. (Multi-operator rows allowed by the schema; SSO callback resolves by explicit operator id, never by assumption.)
- `operator_secret` — unique `(operator_id, name)`; OIDC client secret and future operator-scoped secrets. Write-only via dedicated endpoints; plaintext never persisted, never logged, never returned.
- `inquest_user` — id, `operator_id`, display name, contact channel, `external_subject` (stable provider subject, e.g. Entra `oid`; unique, nullable for pre-SSO rows), `external_issuer` (which provider attested it), `password_salt` / `password_hash` (absent means no local door; never mapped into the domain user), `failed_attempts`, `locked_until`, `local_disabled` (soft SSO-only cutover, reversible), timestamps. Status derived from membership count at read; never stored as intent (D4). First SSO login creates the row (JIT provisioning); authentication never implies authorization.
- `tenant` — `tenant_id` natural key unique, `operator_id`, display name, `contact` (HITL fallback link), status (`active`/`archived`), timestamps.
- `tenant` — `tenant_id` natural key unique, display name, status (`active`/`archived`), timestamps.
- `tenant_membership` — unique `(tenant_id, user_id)`; `is_admin` closed role; `is_default` flag (exactly-one-per-user enforced by per-user serialized grants, same outbox-key discipline as intake — no dialect-split partial indexes); `granted_by`, `reason` (non-empty enforced), `revoked_at` nullable (present means not a member; history readable), timestamps. Operator automatic membership is structural and intentionally has no row.
- `tenant_profile` — gains the revision-minting discipline (content hash on every write) plus the optional `application` subject field per the D6 resolution; existing rows read with it empty and behave exactly as today.
- `application_profile` — natural key `(tenant_id, name)` unique; repos/systems as JSON; owner team plus contact required at review; revision; status; timestamps.
- `tenant_credential` — unique `(tenant_id, name)`; provider; ciphertext; key reference; observed scopes; status (`active`/`revoked`); rotated timestamps. Plaintext never persisted.
- `operator_record` — the lifecycle row: kind (`tenant`/`profile`/`application`/`membership`), state, requester `(user, session tenant)`, reason/ticket, validation report, probe evidence refs, approved revision, reviewer, decision plus reason, timestamps.
- `profile_change` — append-only: tenant, profile name, field, old digest, new digest, operator record ref, actor, timestamp.

Downgrade order is the reverse of creation; newest table first. Offline SQL round-trip covered by the existing migration-chain test.

## Data Structures

Input and output schemas stay separate, frozen, never shared. New shapes: `Operator`, `Tenant`, `Membership`, `UserStanding`, `ApplicationProfile`, `TenantCredential` (metadata only, never the value), `OperatorRecord`, `ProfileChange`, `HitlMessage`/`HitlGuidance` live in the C01 draft and are referenced, not redefined. Session resolution shape: `SessionContext{user_id, tenant_id, is_default_tenant}` minted at session creation, immutable for the session. Ports: existing `ProfilePort`/`GrantPort`/`ProbePort`/`DispatchPort`/`AdvisoryPort`/`IntakePort`/`RunDispatchPort` unchanged; new `OperatorPort` (tenant/user/membership/record lifecycle), `ApplicationProfilePort` (validate/propose/approve-shaped reads plus writes through the record flow), and the foundation `DbSecretStore` behind the existing `SecretStore` protocol. The `message` and `tool_call_id` additions to the LLM wire (prior work) are untouched.

## Interfaces

- **Operator record API** (new edge reads plus intent submits, tenant-scoped, validate-and-delegate): open record, attach scope ask, resubmit after `returned`, approve/reject with reasons, list records by tenant/state. No run coupling; runs never appear in these payloads.
- **Membership administration surface** (same API family): grant/revoke with required reasons, set default, list members with standing (`active`/`suspended` derived live). Revoking the last membership suspends visibly in the response — never an error, never a deletion.
- **Application onboarding surface**: token intake (value in transit only), probe-and-enumerate trigger, candidate repo list with visibility marks, per-repo capture handoff into `onboard_repository`, approval with owner team plus contact.
- **HITL message pull API** (designed in the C01 draft): unacknowledged messages per investigation, guidance submit flipping `acknowledged`. Tenant-scoped; the three absence flavors (`no-user`, `not-a-member`, `no-human-channel`) preserved.
- **Fact review surface** (designed in the C01 draft): proposed facts list plus approve/reject per id, usable any time.
- No CLI or chat surfaces in this phase; the MCP surface stays exactly the repo-graph tools (run control and onboarding writes are never exposed over MCP in this phase).

### Accessibility

API-first surfaces must be machine-readable without color or layout dependence: every endpoint returns structured JSON with stable field names; errors carry codes plus actionable human text (never bare statuses); list endpoints paginate with explicit totals. No human reads raw logs to operate onboarding — the operator record, not log output, is the review surface. Chat and any future human UI inherit these payloads unchanged.

## Impacts on Existing Components

- **C11 profiles**: `TenantProfile` gains no fields except the revision-minting discipline (content hash on write; operators never supply it). New siblings: operator record, membership reads for the session gate (`@tenant_scoped` extended with a membership check, same fail-fast shape), application profile authoring by tenant admins. Grants/probes/dispatch/advisory ports unchanged; grant coverage becomes a warn-only report attached to records.
- **C08 intake**: session resolution happens before accept (no tenant → no session → no writes); profile selection rule made explicit (explicit intent wins, else tenant default, else fail closed); runs pin `profile name + revision` and carry `user_id`; problem-statement duplicate/override behavior unchanged. Vocabulary grounding treats empty-application subjects exactly as bare subjects today; no model changes to frames or jobs beyond the optional subject field.
- **Registry (`onboard_repository`)**: unchanged shape; gains the application link (each capture names its application) and becomes the resolvability authority for profile subjects and application systems. No new component manifest required for this linkage, but a `components/` home for registry should be decided (currently manifest-less).
- **Runtime checkout reader**: unchanged bounds and discipline; GitHub enumeration feeds it candidate roots through the same bounded sweep, never bypassing caps.
- **Routing (R6)**: unchanged tools and loop; admitted application-scoped facts and linked-fact scope widening arrive as data (via C09), never as loop changes.
- **Reasoning loop (C02)**: unchanged turn mechanics; run records gain `user_id` and profile-revision pin (fields, not behavior). HITL absence flavors and the `no-user` test path are C01's, but the run record shape change lands here.
- **C01 draft**: consumes identity (session gate, run `user_id`), scope (pinned revisions), knowledge (C09 prerequisite), and HITL/message/fact surfaces from this design; the draft's open points on sink channel and `submit_dispatch` timing are unaffected.
- **Foundation secrets**: gains `DbSecretStore` plus the `cryptography` dependency; `EnvStore`/`FileStore` and chain semantics untouched. Logging keeps the investigation-id-only rule; the signed content-logging exception is unaffected.
- **Edge (C12)**: new validate-and-delegate routes for operator records, membership, application onboarding, and message/fact review — no repository access from routes, per existing contract.
- **Tests/doubles**: new scripted fakes for operator, membership, application, and credential ports with contract assertions, following the existing `assert_*_port_contract` pattern; no `src/`-importable fakes, per rule.

## Implementation Detail

Module layout (new code only; existing packages untouched):

```text
src/inquest/operator/
  __init__.py  model.py  config.py  services.py
  membership.py      # grant/revoke/default, standing derivation, scope firewall
  onboarding.py      # operator-record lifecycle, validate/prove/review transitions
  applications.py    # application record authoring, repo resolvability, union checks
  credentials.py     # token intake orchestration (accept, probe trigger, store handoff)
  records.py         # DbOperatorStore, DbMembershipStore, DbApplicationStore
                     # (named for what it holds; runs stay C01/C08)
  persistence/       # models.py (rows above), repositories.py, stores.py
src/inquest/foundation/secrets/
  core/db_store.py   # DbSecretStore (SecretStore protocol)
components/c00-operator/  # C00 manifest, interface, config, README, tests (landed)
```

`build_operator_services(pool, profiles, grants, config)` returns the operator ports tuple; `bootstrap/assembly.py` wires it before intake builders (onboarding precedes sources). Every boundary: `@traced` + `@timed` on one shared op string, DEBUG entry plus terminal INFO landmark per the delta contract (counts, keys, digests; content previews only under the signed exception). Session gate: `@tenant_scoped` plus membership lookup, fail closed on non-member, with the `not-a-member` reason distinct from `no-user`.

Component-first structure (no exceptions): the operator slice ships as one component with `manifest.py` (id, name, kind B stateful, owns_state, core package, ports, builder), `interface.py` (re-exports only, one port per build step), `config.py` (re-export of the canonical settings), `README.md` (boundary contract, physical mapping, build order, data storage), and `tests/` holding the component's own suite. Core logic lives only in `src/inquest/operator/` plus the foundation `DbSecretStore`; nothing leaks into C11/C08 packages. Each phase carries its own contract tests per port (`assert_*_port_contract` plus scripted doubles in `tests/doubles/`, never importable from `src/`), and each phase gates independently on `ruff`, `mypy strict`, and its scoped `pytest` run before integration — a red component suite blocks only its own phase, never the tree.

Phase order: phase 1 identity plus membership plus session gate (scripted ports prove the rules); phase 2 operator record plus profile activation gating plus revision minting; phase 3 application records plus GitHub step plus credential store; phase 4 review queues, pull APIs, change records, staleness janitor. Each phase gates on `ruff`, `mypy strict`, `pytest -q`, then integration plus README manifest updates.

## Migrations

Creation order with dependencies: `operator` (no deps) → `tenant` (references operator by value, no cross-chain concern — same metadata chain, plain FK allowed) → `inquest_user` → `tenant_membership` (unique user+tenant, FKs to both) → `operator_record` → `application_profile` (unique tenant+name) → `tenant_credential` (unique tenant+name) → `profile_change` (append-only, references by value). One Alembic chain (metadata), RLS policy per table (`tenant_id = current_setting(...)`; the `operator` singleton row is readable in the operator's own session context and documented as the single exception). Downgrades reverse. Offline SQL round-trip covered by the migration-chain test, extended with the new tables' `CREATE POLICY` assertions.

## Testing Philosophy

### Identity and membership

Golden-test the standing derivation (last revoked suspends, grant reactivates, reason required enforced), the scope firewall (admin acts outside own tenant fail, root acts anywhere with recording), default-tenant invariants (exactly one, auto-fall on revoke), and session creation (no tenant means no session). Cross-tenant leakage tests assert a user of tenant A sees nothing of tenant B through any port.

### Onboarding lifecycle

Drive the record through every edge: validate failures itemized, probe failures return with evidence, review approve mints revision, reject archives with reason, resubmit loops preserve history. Activation without a completed record fails closed; activation without human review is unrepresentable in the transition table.

### Application records and credentials

Repo resolvability against fixture registries (unresolvable warns, invented services fail); candidate-list selection flows into per-repo capture; ciphertext round-trips through `DbSecretStore` with adversarial redaction tests proving values never reach logs; rotation and revocation preserve provenance references.

### Regression pins

Duplicate intake with override creates independent runs; `no-profile` intake fails closed; `not-a-member` session acts fail closed distinctly from `no-user`; suspended users keep history readable.

### Tenant isolation

Four-layer proof per new table: session gate rejects cross-tenant access (user of tenant A sees nothing of tenant B through any port, including review queues and pull APIs); port-level `tenant_id` mismatch rejected even when the session is valid; repository predicates assert tenant on every row; RLS policies block at the database with the session unset. Operator sessions are tested identically — automatic membership grants access, never exemption: the same cross-tenant probes run with a root session scoped to tenant A against tenant B rows and must fail at every layer. No test may pass a tenant id that differs from the session tenant and expect success.

## Documentation Plan

### `docs/design/operator-management.md` (this file, on approval)

**Audience:** Implementers and reviewers.

Promote from draft on sign-off: resolve the sink-channel and `submit_dispatch` timing points inherited from the C01 draft and freeze the table shapes. The component id is settled as C00 (manifest landed); registry's missing `components/` home is the remaining numbering decision. Phases 1–4 build from this file alone.

### `tests/integration/README.md`

**Audience:** Developers.

Document the operator onboarding manifest on phase completion: what the live run proves (record lifecycle against real PG, RLS cross-tenant tests, credential round-trip without value leakage), what stays scripted (GitHub adapter against recorded fixtures until a sandbox org exists), and the deferred review-queue UI.

### `docs/plans/recommendations.md`

**Audience:** Session continuity.

Append decided items on approval (identity model, D1–D10 of this design) and carry the sink-channel and timing points already open on the C01 track. No item left without a status.

## Risks / Trade-offs

### Centralized admin workload

**Risk:** Tenant admins author every application record; app teams wait on them. Throughput concentrates on few humans.

**Mitigation:** App teams contribute evidence on the operator record (repo lists, service names) so admin work is review-shaped, not authoring-shaped; designating additional admins is a single membership flag. If queues still stall, revisit (but that revisits the one-accountable-role decision explicitly, not by drift).

### Credential store as high-value target

**Risk:** `tenant_credential` centralizes every tenant's GitHub tokens behind one key family; a compromised profile key row decrypts that profile's credentials.

**Mitigation:** Per-profile data keys bound blast radius to one profile; RLS plus tenant predicates on every read; rotation and revocation are single recorded acts; the env-held master-key wrap is the documented upgrade that converts obfuscation-plus-hygiene into real at-rest protection. The `cryptography` dependency is pinned and audited like any other.

### Membership as the only standing signal

**Risk:** Derived standing means a bulk import bug or a bad admin script can suspend entire tenants in one write batch.

**Mitigation:** Revocation is per-row recorded with reasons, so mass events are visible and attributable; add a rate/abruptness guard (more than N revocations in one operator session requires a second recorded confirmation) in phase 4 hardening. The rule stays derived — the guardrail sits on the write path, not the model.

### Scope creep into C01/C08 behavior

**Risk:** Onboarding validations (coverage reports, resolvability) tempt run-time enforcement — failing investigations because a profile drifted.

**Mitigation:** Hard boundary stated in code and docs: onboarding advises (records, warnings, review flags); runs decide (pin, route blind, inconclusive). Any enforcement crossing that line needs its own decision entry.

## Open points

0. SSO provider beyond Microsoft (generic OIDC issuer is configured but untested against a second provider; Entra is the only proven path), and session-refresh policy details (re-validate membership on refresh is decided; refresh-token lifetime and rotation cadence are not).
1. Sink channel for HITL notify (email first, proposed) — inherited from the C01 track.
2. `submit_dispatch` phase-3 timing — inherited from the C01 track.
3. Registry's missing `components/` home (`c13`-adjacent numbering must not collide with C00 — sequence in one plan note).
4. Master-key wrap timing for the credential store (upgrade path recorded; no date set).
5. MCP capability grants and audit log — owned here (review C2): enforced through the session gate plus membership reads when the MCP transport opens to onboarding reads; no MCP write surface is planned.
6. Content-logging exception cross-reference — the signed exception (compact redacted DEBUG previews on evidence degradation, default off, prod refusal) is specified in the C01 track; this document consumes it unchanged for operator-debug lines and invents no second rule.
7. Tenant-id case normalization — open sub-point: UI normalizes case before confirming, or matching is byte-exact with case variants as distinct tenants.
