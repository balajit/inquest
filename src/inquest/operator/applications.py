"""Application records. Tenant-owned app identity plus repo resolvability.

An application names the repos, services, and systems one tenant treats as
a unit. Validation resolves every repo against the registry and checks the
asserted service union; inventing repos or services fails closed. Human
review (operator record) decides; this module only reports findings.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Literal, Protocol, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _service_token(service: str) -> str:
    """Normalized service identity: lowercase, punctuation dropped.

    Curators type offers-service where miners read OffersService;
    both name the same deployable. Matching on the normalized form keeps
    casing and separators from inventing false findings.
    """
    return _NON_ALNUM_RE.sub("", service.lower())


logger = get_logger(__name__)


class ApplicationProfile(BaseModel):
    """One onboarded application. The unit operators think in."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    name: str = Field(min_length=1, description="Unique per tenant, immutable.")
    repos: tuple[str, ...] = Field(default=(), description="repo_roots with RegistryDetails rows.")
    services: tuple[str, ...] = Field(
        default=(), description="Asserted, subset of the repo service union."
    )
    systems: tuple[dict[str, str], ...] = Field(
        default=(), description="datasource and system pairs."
    )
    owner_team: str = Field(default="", description="Accountable team.")
    contact: str = Field(default="", description="Human channel; HITL fallback link.")
    credential: str = Field(
        default="", description="Stored credential name used for provider access."
    )
    orgs: tuple[str, ...] = Field(
        default=(),
        description="Provider orgs owning this profile's repos; default scopes for org capture.",
    )
    revision: str = Field(default="", description="Content hash, system-minted.")
    status: str = Field(default="draft", description="draft, active, suspended, archived.")


CandidateStage = Literal["known", "stale", "queued", "cloning", "analyzing", "done"]
"""Candidate lifecycle. Enumeration writes known/stale; the admin flips
selected; the worker only advances queued forward. Never moves backward."""


class RepoCandidate(BaseModel):
    """One enumerated org repo under a profile. Snapshot plus decision state.

    Enumeration snapshots, never evidence: unseen repos enter as known,
    selected is only ever set by the admin, stages advance forward only.
    Captured evidence lives in the registry; this row dies with its profile.
    """

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    profile_name: str = Field(min_length=1, description="Parent profile, immutable.")
    repo_root: str = Field(min_length=1, description="Canonical lowercase org/repo.")
    display_root: str = Field(default="", description="Typed form for display.")
    org: str = Field(default="", description="Bare provider login for grouping.")
    remote_id: str = Field(default="", description="Provider repo id for transfers.")
    selected: bool = Field(default=False, description="Admin decision, never mined.")
    stage: CandidateStage = Field(default="known", description="Lifecycle position.")
    outcome: str = Field(default="", description="Closed outcome bucket when done.")
    detail: str = Field(default="", description="Outcome detail, never secrets.")


class DatasourceBinding(BaseModel):
    """One named connection on the application profile. Names only, never secrets.

    Storage stays a plain string dict per systems entry; decode_binding is the
    sharp seam that parses it. The secret itself lives in the credential store
    under credential; verified flips true only after a passing probe.
    """

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Matches grants and snapshots.")
    dialect: Literal["postgresql", "oracle"] = Field(
        default="postgresql", description="Catalog adapter that reflects this source."
    )
    credential: str = Field(default="", description="Credential-store name, not the secret.")
    schemas: tuple[str, ...] = Field(default=(), description="Approved schemas.")
    tables: tuple[str, ...] = Field(default=(), description="Approved tables.")
    verified: bool = Field(default=False, description="True after a passing probe.")


_BINDING_KEYS = frozenset(
    {"datasource_id", "dialect", "credential", "schemas", "tables", "verified"}
)
"""Closed key set for systems entries. Unknown keys fail closed on typos."""


def _split_list(raw: str) -> tuple[str, ...]:
    """Comma-separated names to a sorted tuple. Blanks drop out."""
    return tuple(sorted({part.strip() for part in raw.split(",") if part.strip()}))


def decode_binding(entry: Mapping[str, str]) -> DatasourceBinding:
    """Parse one systems entry into a binding. Anything off-shape raises."""
    unknown = sorted(set(entry) - _BINDING_KEYS)
    if unknown:
        raise ValueError(f"unknown binding keys: {','.join(unknown)}")
    datasource_id = entry.get("datasource_id", "").strip()
    if not datasource_id:
        raise ValueError("binding datasource_id must be non-blank")
    dialect = entry.get("dialect", "postgresql").strip() or "postgresql"
    if dialect not in ("postgresql", "oracle"):
        raise ValueError(f"unknown binding dialect: {dialect}")
    verified_raw = entry.get("verified", "false").strip().lower()
    if verified_raw in ("true", "1", "yes"):
        verified = True
    elif verified_raw in ("false", "0", "no", ""):
        verified = False
    else:
        raise ValueError(f"binding verified must read true or false: {verified_raw}")
    return DatasourceBinding(
        datasource_id=datasource_id,
        dialect=cast("Literal['postgresql', 'oracle']", dialect),
        credential=entry.get("credential", "").strip(),
        schemas=_split_list(entry.get("schemas", "")),
        tables=_split_list(entry.get("tables", "")),
        verified=verified,
    )


def encode_binding(binding: DatasourceBinding) -> dict[str, str]:
    """Render one binding back to its storage dict. Round-trips through decode."""
    return {
        "datasource_id": binding.datasource_id,
        "dialect": binding.dialect,
        "credential": binding.credential,
        "schemas": ",".join(binding.schemas),
        "tables": ",".join(binding.tables),
        "verified": "true" if binding.verified else "false",
    }


class Finding(BaseModel):
    """One validation finding. Errors block; warnings annotate."""

    model_config = ConfigDict(frozen=True)

    severity: str = Field(description="error or warning.")
    code: str = Field(description="Machine-readable finding kind.")
    detail: str = Field(default="", description="Human-readable note, no secrets.")


@runtime_checkable
class ApplicationRepoResolver(Protocol):
    """Registry reads for validation. Unknown roots answer None, never raise."""

    async def repo_services(self, repo_root: str) -> tuple[str, ...] | None:
        """Services a captured repo hosts, or None when never captured."""
        ...


@traced("operator.application.validate")
@timed("operator.application.validate")
async def validate_application(
    profile: ApplicationProfile, resolver: ApplicationRepoResolver
) -> tuple[Finding, ...]:
    """Check repos resolve and services stay inside the repo union.

    Service identity is derived, not only asserted: the effective set is
    the curator's list plus whatever the listed repos mine, so a profile
    that names its repos never has to restate what the system already
    knows. Errors: invented repos or services (fail closed at review),
    or nothing known at all. Warnings: sibling-relevant overlaps are the
    reviewer's call, recorded here.
    """
    findings: list[Finding] = []
    union: set[str] = set()
    for repo_root in profile.repos:
        services = await resolver.repo_services(repo_root)
        if services is None:
            findings.append(
                Finding(
                    severity="error",
                    code="unknown-repo",
                    detail=f"repo not captured: {repo_root[:128]}",
                )
            )
            continue
        union.update(services)
    if not profile.services and not union:
        findings.append(
            Finding(
                severity="error",
                code="no-services",
                detail="no services asserted and none mined from listed repos",
            )
        )
    folded = {_service_token(service) for service in union}
    for service in profile.services:
        if _service_token(service) not in folded:
            findings.append(
                Finding(
                    severity="error",
                    code="invented-service",
                    detail=f"service served by no listed repo: {service[:128]}",
                )
            )
    if not profile.owner_team or not profile.contact:
        findings.append(
            Finding(
                severity="warning",
                code="no-owner",
                detail="owner team and contact required at review",
            )
        )
    logger.debug(
        "application validated tenant_id=%s name=%s findings=%d",
        profile.tenant_id,
        profile.name,
        len(findings),
    )
    return tuple(findings)


@traced("operator.application.bindings.validate")
@timed("operator.application.bindings.validate")
def validate_bindings(systems: Sequence[Mapping[str, str]]) -> tuple[Finding, ...]:
    """Check systems entries parse as bindings with no duplicate ids.

    Shape problems and duplicate ids are errors. Unverified bindings warn:
    they are recorded but serve no rows until a probe passes. Verified
    bindings without a credential name are errors: there is nothing to probe.
    """
    logger.debug("bindings validated entries=%d", len(systems))
    findings: list[Finding] = []
    seen: set[str] = set()
    for entry in systems:
        try:
            binding = decode_binding(entry)
        except ValueError as exc:
            findings.append(
                Finding(severity="error", code="binding-invalid", detail=str(exc)[:256])
            )
            continue
        if binding.datasource_id in seen:
            findings.append(
                Finding(
                    severity="error",
                    code="binding-duplicate",
                    detail=f"datasource bound twice: {binding.datasource_id[:128]}",
                )
            )
            continue
        seen.add(binding.datasource_id)
        if binding.verified and not binding.credential:
            findings.append(
                Finding(
                    severity="error",
                    code="binding-invalid",
                    detail=f"binding verified without a credential: {binding.datasource_id[:128]}",
                )
            )
        elif not binding.verified:
            findings.append(
                Finding(
                    severity="warning",
                    code="binding-unverified",
                    detail=f"binding serves no rows until verified: {binding.datasource_id[:128]}",
                )
            )
    logger.info(
        "bindings validation completed entries=%d errors=%d warnings=%d",
        len(systems),
        sum(1 for finding in findings if finding.severity == "error"),
        sum(1 for finding in findings if finding.severity == "warning"),
    )
    return tuple(findings)


class RepoDatasourceView(Protocol):
    """Registry rows as validation sees them. Ignores shape the author set."""

    @property
    def repo_root(self) -> str: ...
    @property
    def datasources(self) -> Sequence[str]: ...
    @property
    def datasource_schemas(self) -> Mapping[str, Sequence[str]]: ...
    @property
    def ignored_findings(self) -> Sequence[str]: ...
    @property
    def evidence(self) -> Mapping[str, object]: ...


def validate_repo_datasources(
    systems: Sequence[Mapping[str, str]],
    rows: Mapping[str, RepoDatasourceView],
) -> tuple[Finding, ...]:
    """Check repo datasource claims resolve to bindings with approved schemas.

    Unknown datasource ids are errors: the author defines the binding, trims
    the claim, or records an explicit ignore. Schemas outside a binding's
    approved scope are errors for the same reason. Ignored codes skip
    silently; ignoring is the author's recorded decision, not a pass.
    """
    findings: list[Finding] = []
    scopes: dict[str, set[str]] = {}
    for entry in systems:
        try:
            binding = decode_binding(entry)
        except ValueError:
            continue
        if binding.datasource_id not in scopes:
            scopes[binding.datasource_id] = set(binding.schemas)
    for repo_root in sorted(rows):
        row = rows[repo_root]
        ignored = set(row.ignored_findings)
        mined_raw = dict(row.evidence or {}).get("mined_datasources", [])
        mined: set[str] = set()
        if isinstance(mined_raw, list):
            mined = {str(item) for item in mined_raw}
        associated = [str(item) for item in row.datasources]
        claimed = {
            str(datasource_id): [str(item) for item in row.datasource_schemas[datasource_id]]
            for datasource_id in row.datasource_schemas
        }
        for datasource_id in sorted(set(associated) | set(claimed)):
            schemas = claimed.get(datasource_id, [])
            if datasource_id in mined and datasource_id not in claimed:
                continue
            if datasource_id not in scopes:
                if "unbound-datasource" in ignored:
                    continue
                findings.append(
                    Finding(
                        severity="error",
                        code="unbound-datasource",
                        detail=(
                            f"repo claims unknown datasource: {repo_root[:128]} "
                            f"uses {datasource_id[:128]}"
                        ),
                    )
                )
                continue
            approved = scopes[datasource_id]
            if not approved:
                continue
            outside = sorted({item for item in schemas if item not in approved})
            if outside and "schema-not-approved" not in ignored:
                findings.append(
                    Finding(
                        severity="error",
                        code="schema-not-approved",
                        detail=(
                            f"repo claims schemas outside the approved scope: "
                            f"{repo_root[:128]} {datasource_id[:128]} "
                            f"uses {', '.join(outside)[:256]}"
                        ),
                    )
                )
    logger.debug("repo datasources validated repos=%d findings=%d", len(rows), len(findings))
    return tuple(findings)


def union_services(
    entries: tuple[tuple[str, tuple[str, ...]], ...],
) -> tuple[str, ...]:
    """Union of repo service lists, sorted. Pure helper for review display."""
    union: set[str] = set()
    for _, services in entries:
        union.update(services)
    return tuple(sorted(union))


__all__ = [
    "ApplicationProfile",
    "ApplicationRepoResolver",
    "DatasourceBinding",
    "Finding",
    "decode_binding",
    "encode_binding",
    "RepoDatasourceView",
    "union_services",
    "validate_application",
    "validate_bindings",
    "validate_repo_datasources",
]
