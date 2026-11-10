"""One-shot GitHub org capture. Enumerate, clone bounded-parallel, record.

One request captures the whole org at concurrency 4 over a dedicated clone
pool — never the shared blocking bridge the data plane lives on. The token
is verified before enumeration so a dead token fails in seconds, and three
consecutive auth failures abort the run instead of burning the roster.
Failures land in a listed group with a typed indicator; nothing retries
inside the system.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import SecretStr

from inquest.code_intel.capabilities import scan_repo_capabilities
from inquest.code_intel.checkout_analysis import (
    CheckoutAnalysis,
    analyze_checkout,
    collect_xml_documents,
)
from inquest.code_intel.service_names import extract_provides, extract_service_names
from inquest.code_intel.spring.datasources import NamedDatasource, extract_named_datasources
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.datasources import (
    DatasourceCatalogPort,
    ensure_catalog_entries,
    ensure_named_entries,
)
from inquest.operator.github import GitHubClient, GitHubError
from inquest.registry.assembly import onboard_repository
from inquest.registry.model import RepositoryDetails
from inquest.registry.resolve import (
    mark_adopted,
    partition_adoptable,
    resolve_registry,
)
from inquest.runtime.checkout import read_checkout
from inquest.runtime.clone_lock import hold_clone_lock
from inquest.runtime.git_clone import (
    CloneAuthFailed,
    CloneError,
    CloneFailed,
    ClonePort,
    CloneTimeout,
    checkout_dir,
    clone_base,
)

if TYPE_CHECKING:
    from inquest.operator.applications import RepoCandidate

logger = get_logger(__name__)

_CLONE_CONCURRENCY = 4
"""Parallel clones per run. Dedicated pool, sized for bulk import."""

_CLONE_TIMEOUT_S = 120.0
"""Per-repo clone deadline. Matches the single-capture act."""

_AUTH_ABORT_STRIKES = 3
"""Consecutive auth failures that abort a run. Same signal, less burn."""

_EPHEMERAL_TTL_S = 7 * 24 * 3600.0
"""Branch-override checkout lifetime. Swept opportunistically, never by daemon."""

OutcomeKind = Literal[
    "captured",
    "auth_failed",
    "not_found",
    "timeout",
    "failed",
    "skipped_auth",
    "transferred",
]
"""Closed outcome vocabulary. One bucket per repo, no silent drops."""


@dataclass
class OrgRepoOutcome:
    """One repo's fate in a run. Indicators, never secrets."""

    repo_root: str
    display_root: str
    outcome: OutcomeKind
    revision: str = ""
    detail: str = ""


@dataclass
class OrgCaptureRun:
    """One org run. Mutated by the worker, read as snapshots by status."""

    run_id: str
    tenant_id: str
    app_name: str
    org: str
    credential_name: str
    operator_id: str = ""
    state: Literal["running", "done", "refused"] = "running"
    truncated: bool = False
    detail: str = ""
    outcomes: list[OrgRepoOutcome] = field(default_factory=list)


_RUNS: dict[str, OrgCaptureRun] = {}
"""Live run records. Single process; restart loses the run, re-run is cheap."""

_CLONE_POOL = ThreadPoolExecutor(
    max_workers=_CLONE_CONCURRENCY, thread_name_prefix="inquest-org-clone"
)
"""Dedicated clone pool. Created once, never per call, never the shared bridge."""

_ANALYZE_CONCURRENCY = 2
"""Parallel analyses per run. Tree-sitter over full checkouts never rides
the clone pool, or analysis would stall the clones behind it."""

_ANALYZE_POOL = ThreadPoolExecutor(
    max_workers=_ANALYZE_CONCURRENCY, thread_name_prefix="inquest-org-analyze"
)
"""Dedicated analyze pool. Created once, sized for CPU-bound tree walks."""


def start_run_record(
    tenant_id: str, app_name: str, org: str, credential_name: str, operator_id: str = ""
) -> OrgCaptureRun:
    """Mint a run record and publish it for status polling."""
    run = OrgCaptureRun(
        run_id=uuid.uuid4().hex,
        tenant_id=tenant_id,
        app_name=app_name,
        org=org,
        credential_name=credential_name,
        operator_id=operator_id,
    )
    _RUNS[run.run_id] = run
    return run


def get_run(run_id: str) -> OrgCaptureRun | None:
    """One run record, or None when never started here."""
    return _RUNS.get(run_id)


def bucket_for(exc: BaseException) -> OutcomeKind:
    """Map a clone failure onto the closed outcome vocabulary."""
    if isinstance(exc, CloneAuthFailed):
        return "auth_failed"
    if isinstance(exc, CloneTimeout):
        return "timeout"
    if isinstance(exc, CloneFailed) and "not an empty checkout" in str(exc):
        return "failed"
    if isinstance(exc, CloneFailed) and "not found" in str(exc).lower():
        return "not_found"
    return "failed"


def sanitize_branch(branch: str) -> str:
    """Filesystem-safe branch slug plus a disambiguator when lossy."""
    raw = branch.strip()
    if not raw:
        return "branch"
    cleaned = "".join(char if char.isalnum() or char in "._-" else "_" for char in raw).strip("._-")
    if not cleaned:
        cleaned = "branch"
    if cleaned != raw:
        digest = hashlib.sha1(branch.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned}-{digest}"
    return cleaned


def ephemeral_branch_dir(
    base: Path, tenant_id: str, canonical: str, branch: str, operator_id: str = ""
) -> Path:
    """Sibling checkout for a branch override. Never the canonical dir."""
    org, _, repo = canonical.partition("/")
    if operator_id:
        return base / operator_id / tenant_id / org / f"{repo}@{sanitize_branch(branch)}"
    return base / tenant_id / org / f"{repo}@{sanitize_branch(branch)}"


def sweep_ephemeral_checkouts(base: Path, ttl_s: float = _EPHEMERAL_TTL_S) -> int:
    """Drop expired branch-override checkouts. Counts, never raises."""
    dropped = 0
    if not base.is_dir():
        return 0
    now = time.time()
    try:
        candidates = [path for path in base.rglob("*@*") if path.is_dir()]
    except OSError:
        return 0
    for path in candidates:
        try:
            if now - path.stat().st_mtime > ttl_s:
                shutil.rmtree(path, ignore_errors=True)
                dropped += 1
        except OSError:
            continue
    if dropped:
        logger.info("ephemeral checkouts swept dropped=%d", dropped)
    return dropped


async def _run_clone(
    clone: ClonePort,
    remote_url: str,
    dest: Path,
    branch: str | None,
    token: SecretStr | None,
) -> object:
    """One clone on the dedicated pool. The loop never blocks on git."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _CLONE_POOL,
        functools.partial(clone.clone, remote_url, dest, branch, token, _CLONE_TIMEOUT_S),
    )


def _analyze_checkout_sync(
    dest: Path, canonical: str, known: Mapping[str, Sequence[str]] | None = None
) -> CheckoutAnalysis:
    """Read one finished clone and mine capture content. Never raises.

    Corpus and descriptor reads fail soft to empty documents; the analyzer
    itself falls back per part, so analysis never fails a capture.
    """
    try:
        facts_docs = list(read_checkout(dest).facts_docs)
    except Exception:
        facts_docs = []
    try:
        xml_docs = collect_xml_documents(dest)
    except Exception:
        xml_docs = []
    return analyze_checkout(dest, canonical, facts_docs, xml_docs, known)


async def _analyze_checkout(
    dest: Path, canonical: str, known: Mapping[str, Sequence[str]] | None = None
) -> CheckoutAnalysis:
    """One analysis on the dedicated pool. The loop never blocks on trees."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _ANALYZE_POOL, functools.partial(_analyze_checkout_sync, dest, canonical, known)
    )


def mine_provisional(
    dest: Path, canonical: str
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Services, datasources, and provides mined from the checkout. Never asserted.

    Empty is a legal result: no manifests means no service proposals, no
    datasource kinds means no scopes, and no coordinates means no provides
    — never the slug, canonical root, or directory name as a fallback.
    Mining never fails a capture: doubles and odd trees mine nothing.
    """
    try:
        names = tuple(proposal.name for proposal in extract_service_names(dest) if proposal.name)
    except Exception:
        names = ()
    try:
        kinds = tuple(scan_repo_capabilities(dest).datasource_kinds)
    except Exception:
        kinds = ()
    try:
        coordinates = tuple(
            proposal.coordinate for proposal in extract_provides(dest) if proposal.coordinate
        )
    except Exception:
        coordinates = ()
    return (names, kinds, coordinates)


@traced("operator.org.capture_repo")
@timed("operator.org.capture_repo")
async def _capture_one(
    *,
    github_repo_full_name: str,
    remote_id: str,
    default_branch: str,
    tenant_id: str,
    operator_id: str = "",
    token: SecretStr | None,
    clone: ClonePort,
    registry: object,
    survivors: dict[str, str],
    analyze: bool = False,
    on_cloned: Callable[[], Awaitable[None]] | None = None,
    known_datasources: Mapping[str, Sequence[str]] | None = None,
    catalog: DatasourceCatalogPort | None = None,
) -> OrgRepoOutcome:
    """Clone and record one org member. Transfer and lock outcomes included.

    With analyze set, the finished clone runs the full checkout analysis
    on the dedicated pool (services, datasource kinds, owned tables) instead
    of the cheap mine, and on_cloned fires first so the caller can mark the
    analyzing stage before the tree walk starts. Mined datasource kinds
    ensure tenant catalog rows (supported dialects only) so later captures
    and adoption see them; the evidence records what was ensured or skipped.
    """
    logger.debug(
        "org member capture requested tenant_id=%s repo-set=%s",
        tenant_id,
        bool(github_repo_full_name),
    )
    canonical = github_repo_full_name.strip().lower().strip("/")
    if remote_id and remote_id in survivors and survivors[remote_id] != canonical:
        survivor = survivors[remote_id]
        logger.warning(
            "org member transferred tenant_id=%s survivor=%s dropped=%s",
            tenant_id,
            survivor,
            canonical,
        )
        return OrgRepoOutcome(
            repo_root=canonical,
            display_root=github_repo_full_name.strip().strip("/"),
            outcome="transferred",
            detail=f"already recorded as {survivor}",
        )
    segments = canonical.split("/")
    dest = checkout_dir(operator_id, tenant_id, canonical) if operator_id else None
    if dest is None:
        dest = clone_base() / tenant_id / segments[0] / segments[1]
    remote_url = f"https://github.com/{canonical}"
    try:
        with hold_clone_lock(dest):
            result = await _run_clone(clone, remote_url, dest, None, token)
    except CloneError as exc:
        outcome = bucket_for(exc)
        logger.warning(
            "org member capture failed tenant_id=%s outcome=%s",
            tenant_id,
            outcome,
            exc_info=True,
        )
        return OrgRepoOutcome(
            repo_root=canonical,
            display_root=github_repo_full_name.strip().strip("/"),
            outcome=outcome,
            detail=str(exc)[:200],
        )
    revision = str(getattr(result, "revision_sha", ""))
    branch = str(getattr(result, "branch", "") or default_branch or "main")
    if analyze:
        if on_cloned is not None:
            await on_cloned()
        analysis = await _analyze_checkout(dest, canonical, known_datasources)
        services, datasources, owns = (
            analysis.services,
            analysis.datasources,
            analysis.owns,
        )
        provides = analysis.provides
        analyzed = True
    else:
        services, datasources, provides = await asyncio.get_running_loop().run_in_executor(
            _CLONE_POOL, functools.partial(mine_provisional, dest, canonical)
        )
        owns, analyzed = (), False
    ensured: list[str] = []
    skipped_kinds: list[str] = []
    ensured_named: list[str] = []
    skipped_named: list[str] = []
    named: tuple[NamedDatasource, ...] = ()
    if catalog is not None:
        ensured, skipped_kinds = await ensure_catalog_entries(catalog, tenant_id, datasources)
        loop = asyncio.get_running_loop()
        named = await loop.run_in_executor(
            _CLONE_POOL, functools.partial(extract_named_datasources, dest)
        )
        ensured_named, skipped_named = await ensure_named_entries(
            catalog,
            tenant_id,
            tuple((entry.name, entry.kind, entry.database) for entry in named),
        )
    jndi_claims: dict[str, list[str]] = {
        entry.name: [] for entry in named if "jndi-lookup" in entry.source
    }
    details = onboard_repository(
        tenant_id,
        canonical,
        segments[1],
        services,
        datasources,
        "",
        owns=owns,
        kind="library",
        provides=provides,
        datasource_schemas=(analysis.datasource_claims if analyze else None) or jndi_claims or None,
        source_revision=revision,
        evidence={
            "branch": branch,
            "remote_id": remote_id,
            "display_root": github_repo_full_name.strip().strip("/"),
            "provisional": True,
            "analyzed": analyzed,
            "kind_source": "default",
            "mined_services": list(services),
            "mined_datasources": list(datasources),
            **({"catalog_ensured": ensured} if ensured else {}),
            **({"catalog_skipped_unsupported": skipped_kinds} if skipped_kinds else {}),
            **({"catalog_named_ensured": ensured_named} if ensured_named else {}),
            **({"catalog_named_skipped": skipped_named} if skipped_named else {}),
            **(
                {
                    "named_datasources": [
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
                }
                if named
                else {}
            ),
        },
    )
    try:
        stored: RepositoryDetails = await registry.record(details)  # type: ignore[attr-defined]
        lister = getattr(registry, "list_for_tenant", None)
        if callable(lister):
            rows = await lister(tenant_id)
            before = {row.repo_root: row.registry_digest for row in rows}
            for row in resolve_registry(tuple(rows)):
                if row.registry_digest != before.get(row.repo_root):
                    await registry.record(row)  # type: ignore[attr-defined]
            logger.debug(
                "registry resolution recomputed tenant_id=%s repo_root=%s rows=%d",
                tenant_id,
                canonical,
                len(rows),
            )
    except Exception as exc:
        logger.warning(
            "org member record failed tenant_id=%s repo_root=%s",
            tenant_id,
            canonical,
            exc_info=True,
        )
        return OrgRepoOutcome(
            repo_root=canonical,
            display_root=github_repo_full_name.strip().strip("/"),
            outcome="failed",
            detail=f"{type(exc).__name__}: {str(exc)[:160]}",
        )
    if remote_id:
        survivors[remote_id] = canonical
    logger.info(
        "org member captured tenant_id=%s repo_root=%s revision=%s",
        tenant_id,
        canonical,
        revision[:12],
    )
    return OrgRepoOutcome(
        repo_root=canonical,
        display_root=github_repo_full_name.strip().strip("/"),
        outcome="captured",
        revision=stored.source_revision,
    )


async def _record_profile_repos(
    *,
    applications: object | None,
    tenant_id: str,
    app_name: str,
    members: object,
    outcomes: list[OrgRepoOutcome],
    survivors: dict[str, str],
) -> None:
    """Union successfully recorded roots into the target profile's repos.

    Captured members join under their new root; transferred members join
    under their survivor root. Failed, skipped, and unrecorded members never
    join: validation fails closed on repos with no registry row. A profile
    deleted mid-run skips quietly; an absent store skips silently by design.
    """
    if applications is None:
        return
    remote_of = {
        str(member.full_name).strip().lower().strip("/"): str(member.remote_id)
        for member in (members if isinstance(members, tuple) else ())
    }
    recorded: set[str] = set()
    for outcome in outcomes:
        if outcome.outcome == "captured":
            recorded.add(outcome.repo_root)
        elif outcome.outcome == "transferred":
            survivor = survivors.get(remote_of.get(outcome.repo_root, ""))
            if survivor:
                recorded.add(survivor)
    if not recorded:
        return
    try:
        profile = await applications.get(tenant_id, app_name)  # type: ignore[attr-defined]
    except Exception:
        logger.warning(
            "org capture profile read failed tenant_id=%s app=%s",
            tenant_id,
            app_name,
            exc_info=True,
        )
        return
    if profile is None:
        logger.warning("org capture profile gone tenant_id=%s app=%s", tenant_id, app_name)
        return
    merged = sorted(set(profile.repos) | recorded)
    if set(merged) <= set(profile.repos):
        return
    try:
        await applications.put(  # type: ignore[attr-defined]
            profile.model_copy(update={"repos": tuple(merged)})
        )
    except Exception:
        logger.warning(
            "org capture profile link failed tenant_id=%s app=%s",
            tenant_id,
            app_name,
            exc_info=True,
        )
        return
    logger.info("org capture linked tenant_id=%s app=%s repos=%d", tenant_id, app_name, len(merged))


@traced("operator.org.capture_run")
@timed("operator.org.capture_run")
async def run_org_capture(
    *,
    run: OrgCaptureRun,
    org: str,
    token: SecretStr | None,
    github: GitHubClient,
    clone: ClonePort,
    registry: object,
    applications: object | None = None,
    catalog: DatasourceCatalogPort | None = None,
) -> OrgCaptureRun:
    """Execute one org run to completion. Outcomes listed, nothing retried.

    Probe-first: a dead token refuses the run before enumeration. Three
    consecutive auth failures abort the remainder as skipped-auth. Recorded
    members join the target profile's repos through _record_profile_repos
    when a store is provided; without one the rows land unlinked.
    """
    logger.debug(
        "org capture run started tenant_id=%s app=%s org-set=%s",
        run.tenant_id,
        run.app_name,
        bool(org),
    )
    try:
        if token is not None:
            await github.verify_token(token)
    except GitHubError as exc:
        run.state = "refused"
        run.detail = str(exc)[:200]
        logger.warning(
            "org capture refused tenant_id=%s detail=%s",
            run.tenant_id,
            run.detail,
            exc_info=True,
        )
        return run
    try:
        members, truncated = await github.list_repos(token or SecretStr(""), org)
    except GitHubError as exc:
        run.state = "refused"
        run.detail = str(exc)[:200]
        logger.warning(
            "org capture refused tenant_id=%s detail=%s",
            run.tenant_id,
            run.detail,
            exc_info=True,
        )
        return run
    run.truncated = truncated
    existing: dict[str, str] = {}
    try:
        rows = await registry.list_for_tenant(run.tenant_id)  # type: ignore[attr-defined]
    except Exception:
        rows = []
        logger.warning(
            "org capture registry read failed tenant_id=%s", run.tenant_id, exc_info=True
        )
    for row in rows:
        remote_id = str((row.evidence or {}).get("remote_id", ""))
        if remote_id:
            existing.setdefault(remote_id, row.repo_root)
    semaphore = asyncio.Semaphore(_CLONE_CONCURRENCY)
    strikes = 0
    outcomes: list[OrgRepoOutcome] = []
    have_roots: set[str] = set()

    async def _guarded(full_name: str, remote_id: str, default_branch: str) -> OrgRepoOutcome:
        async with semaphore:
            try:
                return await _capture_one(
                    github_repo_full_name=full_name,
                    remote_id=remote_id,
                    default_branch=default_branch,
                    tenant_id=run.tenant_id,
                    operator_id=run.operator_id,
                    token=token,
                    clone=clone,
                    registry=registry,
                    survivors=existing,
                    catalog=catalog,
                )
            except Exception as exc:
                logger.warning(
                    "org member capture crashed tenant_id=%s",
                    run.tenant_id,
                    exc_info=True,
                )
                canonical = full_name.strip().lower().strip("/")
                return OrgRepoOutcome(
                    repo_root=canonical,
                    display_root=full_name,
                    outcome="failed",
                    detail=f"{type(exc).__name__}: {str(exc)[:160]}",
                )

    pairs = [
        (
            member.full_name,
            asyncio.create_task(
                _guarded(member.full_name, member.remote_id, member.default_branch)
            ),
        )
        for member in members
    ]
    tasks = [task for _, task in pairs]
    for future in asyncio.as_completed(tasks):
        try:
            outcome = await future
        except asyncio.CancelledError:
            continue
        if outcome.repo_root in have_roots:
            continue
        outcomes.append(outcome)
        have_roots.add(outcome.repo_root)
        strikes = strikes + 1 if outcome.outcome == "auth_failed" else 0
        if strikes >= _AUTH_ABORT_STRIKES:
            logger.warning(
                "org capture aborting tenant_id=%s strikes=%d",
                run.tenant_id,
                strikes,
            )
            for _, task in pairs:
                if not task.done():
                    task.cancel()
            break
    for full_name, task in pairs:
        canonical = full_name.strip().lower().strip("/")
        if canonical in have_roots:
            continue
        if task.done() and not task.cancelled():
            try:
                late = task.result()
            except Exception:  # Defensive: _guarded never raises, but never hang the run.
                continue
            if late.repo_root not in have_roots:
                outcomes.append(late)
                have_roots.add(late.repo_root)
        else:
            # A cancelled task may still finish its clone in the pool thread;
            # the record is idempotent, so the next run converges.
            outcomes.append(
                OrgRepoOutcome(
                    repo_root=canonical,
                    display_root=full_name,
                    outcome="skipped_auth",
                    detail="run aborted after repeated auth failures",
                )
            )
            have_roots.add(canonical)
    # NOTE: as_completed reorders; sort by root for stable polled reads.
    run.outcomes = sorted(outcomes, key=lambda o: o.repo_root)
    run.state = "done"
    await _record_profile_repos(
        applications=applications,
        tenant_id=run.tenant_id,
        app_name=run.app_name,
        members=members,
        outcomes=run.outcomes,
        survivors=existing,
    )
    logger.info(
        "org capture run completed tenant_id=%s org-set=%s captured=%d failed=%d",
        run.tenant_id,
        bool(org),
        sum(1 for o in run.outcomes if o.outcome == "captured"),
        sum(1 for o in run.outcomes if o.outcome not in ("captured", "transferred")),
    )
    await _auto_adopt_captured(registry, catalog, run.tenant_id)
    return run


async def _auto_adopt_captured(
    registry: object, catalog: DatasourceCatalogPort | None, tenant_id: str
) -> int:
    """Adopt eligible rows at run end. Same rules as the manual route.

    Already-adopted rows pass silently; nothing here can fail a run.
    Returns the adopted count for the landmark log.
    """
    if catalog is None:
        return 0
    try:
        lister = getattr(registry, "list_for_tenant", None)
        recorder = getattr(registry, "record", None)
        cat_lister = getattr(catalog, "list_for_tenant", None)
        if not callable(lister) or not callable(recorder) or not callable(cat_lister):
            return 0
        rows = await lister(tenant_id)
        catalog_ids = {row.datasource_id for row in await cat_lister(tenant_id)}
        adoptable, _ = partition_adoptable(tuple(rows), catalog_ids)
        adopted = 0
        for row in adoptable:
            await recorder(mark_adopted(row))
            adopted += 1
    except Exception:
        logger.warning("run auto-adopt failed tenant_id=%s", tenant_id, exc_info=True)
        return 0
    if adopted:
        logger.info("run auto-adopted tenant_id=%s adopted=%d", tenant_id, adopted)
    return adopted


@traced("operator.org.capture_selected")
@timed("operator.org.capture_selected")
async def run_selected_capture(
    *,
    run: OrgCaptureRun,
    roots: list[RepoCandidate],
    token: SecretStr | None,
    clone: ClonePort,
    registry: object,
    candidates: object,
    applications: object | None = None,
    known_datasources: Mapping[str, Sequence[str]] | None = None,
    catalog: DatasourceCatalogPort | None = None,
) -> OrgCaptureRun:
    """Execute one chained run over claimed candidates. Clone, analyze, record.

    Each root moves cloning to analyzing to done with its outcome stamped
    on the candidate row, so polling sees the chain, not just the end. The
    finished clone runs the full checkout analysis on the dedicated pool
    (services, datasource kinds, owned tables, JNDI-matched claims against
    the known datasource ids), records with evidence.analyzed plus
    provisional, and stamps the candidate done with its outcome. Three
    consecutive auth failures abort the remainder as skipped-auth.
    """
    from inquest.operator.github import GitHubRepo

    logger.debug(
        "selected capture run started tenant_id=%s app=%s roots=%d",
        run.tenant_id,
        run.app_name,
        len(roots),
    )
    existing: dict[str, str] = {}
    try:
        rows = await registry.list_for_tenant(run.tenant_id)  # type: ignore[attr-defined]
    except Exception:
        rows = []
        logger.warning(
            "selected capture registry read failed tenant_id=%s", run.tenant_id, exc_info=True
        )
    for row in rows:
        remote_id = str((row.evidence or {}).get("remote_id", ""))
        if remote_id:
            existing.setdefault(remote_id, row.repo_root)

    semaphore = asyncio.Semaphore(_CLONE_CONCURRENCY)
    strikes = 0
    outcomes: list[OrgRepoOutcome] = []

    async def _guarded(candidate: RepoCandidate) -> OrgRepoOutcome:
        async with semaphore:
            try:
                await candidates.advance_stage(  # type: ignore[attr-defined]
                    run.tenant_id, run.app_name, candidate.repo_root, "cloning"
                )
                outcome = await _capture_one(
                    github_repo_full_name=candidate.display_root or candidate.repo_root,
                    remote_id=candidate.remote_id,
                    default_branch="",
                    tenant_id=run.tenant_id,
                    operator_id=run.operator_id,
                    token=token,
                    clone=clone,
                    registry=registry,
                    survivors=existing,
                    analyze=True,
                    on_cloned=functools.partial(_mark_analyzing, candidate),
                    known_datasources=known_datasources,
                    catalog=catalog,
                )
                return outcome
            except Exception as exc:
                logger.warning(
                    "selected capture crashed tenant_id=%s repo_root=%s",
                    run.tenant_id,
                    candidate.repo_root,
                    exc_info=True,
                )
                canonical = candidate.repo_root.strip().lower().strip("/")
                return OrgRepoOutcome(
                    repo_root=canonical,
                    display_root=candidate.display_root or candidate.repo_root,
                    outcome="failed",
                    detail=f"{type(exc).__name__}: {str(exc)[:160]}",
                )
        # NOTE: the analyzing mark and the done stamp happen inside the
        # capture and below, never here, so a cancelled capture cannot
        # leave the candidate in a pre-done stage without an outcome.

    async def _mark_analyzing(candidate: RepoCandidate) -> None:
        await candidates.advance_stage(  # type: ignore[attr-defined]
            run.tenant_id, run.app_name, candidate.repo_root, "analyzing"
        )

    async def _stamp_done(candidate: RepoCandidate, outcome: OrgRepoOutcome) -> None:
        await candidates.advance_stage(  # type: ignore[attr-defined]
            run.tenant_id,
            run.app_name,
            candidate.repo_root,
            "done",
            outcome=outcome.outcome,
            detail=outcome.detail,
        )

    pairs = [(candidate, asyncio.create_task(_guarded(candidate))) for candidate in roots]
    tasks = [task for _, task in pairs]
    have_roots: set[str] = set()
    for future in asyncio.as_completed(tasks):
        try:
            outcome = await future
        except asyncio.CancelledError:
            continue
        if outcome.repo_root in have_roots:
            continue
        outcomes.append(outcome)
        have_roots.add(outcome.repo_root)
        await _stamp_done(
            next(root for root in roots if root.repo_root == outcome.repo_root),
            outcome,
        )
        strikes = strikes + 1 if outcome.outcome == "auth_failed" else 0
        if strikes >= _AUTH_ABORT_STRIKES:
            logger.warning(
                "selected capture aborting tenant_id=%s strikes=%d",
                run.tenant_id,
                strikes,
            )
            for task in tasks:
                if not task.done():
                    task.cancel()
            break
    done_roots = {outcome.repo_root for outcome in outcomes}
    for candidate in roots:
        if candidate.repo_root in done_roots:
            continue
        outcomes.append(
            OrgRepoOutcome(
                repo_root=candidate.repo_root,
                display_root=candidate.display_root or candidate.repo_root,
                outcome="skipped_auth",
                detail="run aborted after repeated auth failures",
            )
        )
        await candidates.advance_stage(  # type: ignore[attr-defined]
            run.tenant_id,
            run.app_name,
            candidate.repo_root,
            "done",
            outcome="skipped_auth",
            detail="run aborted after repeated auth failures",
        )
    run.outcomes = sorted(outcomes, key=lambda o: o.repo_root)
    run.state = "done"
    await _record_profile_repos(
        applications=applications,
        tenant_id=run.tenant_id,
        app_name=run.app_name,
        members=tuple(
            GitHubRepo(
                full_name=candidate.display_root or candidate.repo_root,
                remote_id=candidate.remote_id,
            )
            for candidate in roots
        ),
        outcomes=run.outcomes,
        survivors=existing,
    )
    logger.info(
        "selected capture run completed tenant_id=%s captured=%d failed=%d",
        run.tenant_id,
        sum(1 for o in run.outcomes if o.outcome == "captured"),
        sum(1 for o in run.outcomes if o.outcome not in ("captured", "transferred")),
    )
    await _auto_adopt_captured(registry, catalog, run.tenant_id)
    return run


__all__ = [
    "OrgCaptureRun",
    "OrgRepoOutcome",
    "bucket_for",
    "ephemeral_branch_dir",
    "get_run",
    "mine_provisional",
    "run_org_capture",
    "run_selected_capture",
    "sanitize_branch",
    "start_run_record",
    "sweep_ephemeral_checkouts",
]
