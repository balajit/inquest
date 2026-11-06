"""Deterministic intake acceptance. Frame, triage, validate intent, record."""

from __future__ import annotations

import uuid

from inquest.foundation.context import scoped
from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.intake.config import IntakeConfig
from inquest.intake.framing import extract_references, fingerprint_problem, resolve_kind
from inquest.intake.model import (
    BatchIntakeRequest,
    BatchIntakeResult,
    IntakeJob,
    IntakeRequest,
    IntentTemplate,
    JobDisposition,
    JobKind,
    ProblemFrame,
    RunDispatchPort,
)
from inquest.intake.persistence.stores import DbFrameStore, DbJobStore
from inquest.intake.vocabulary import VocabularyPort, VocabularySnapshot
from inquest.profiles.dispatch import (
    DispatchIntent,
    DispatchRejectedError,
    DispatchRejectReason,
    DispatchTarget,
)
from inquest.profiles.grants import GrantPort, GrantReason
from inquest.profiles.model import ProfilePort, ProfileStatus, TenantProfile

logger = get_logger(__name__)

_FRAME_VERSION = "v2"
_EXCERPT_CHARS = 500

_KIND_ACTIONS: dict[JobKind, str] = {
    JobKind.INCIDENT: "probe.run",
    JobKind.LOOKUP: "run.lookup",
    JobKind.META_INVESTIGATION: "investigate.run",
}


class IntakeValidationError(ValueError):
    """Intake refused. Fail-closed before any row is written."""


def _mint_investigation_id() -> str:
    """One run scope per accepted submission. Matches the scripted fake shape."""
    return f"i-{uuid.uuid4().hex[:12]}"


def plan_batch(tenant_id: str, problems: list[str]) -> tuple[list[str], list[int], dict[int, int]]:
    """Fingerprints plus first-seen indices plus repeat-to-first map.

    Pure: fingerprint equality only, no I/O, deterministic for identical input order.
    """
    fingerprints: list[str] = []
    first_seen: list[int] = []
    first_by_fingerprint: dict[str, int] = {}
    repeats: dict[int, int] = {}
    for index, problem in enumerate(problems):
        _, fingerprint = fingerprint_problem(tenant_id, problem)
        fingerprints.append(fingerprint)
        first = first_by_fingerprint.get(fingerprint)
        if first is None:
            first_by_fingerprint[fingerprint] = index
            first_seen.append(index)
        else:
            repeats[index] = first
    return fingerprints, first_seen, repeats


def _completed_log_fields(
    profile: TenantProfile | None,
    view: VocabularySnapshot | None,
) -> tuple[str, str, int, int]:
    """Landmark identifiers. Dashes and zeros when vocabulary did not run."""
    if profile is None:
        return "-", "-", 0, 0
    tables = len(view.tables) if view is not None else 0
    terms = len(view.terms) if view is not None else 0
    return profile.name, profile.revision, tables, terms


def _resolve_profile(
    profiles: ProfilePort, tenant_id: str, pinned: str | None
) -> TenantProfile | None:
    """Default-then-first active profile; template pin wins when given."""
    if pinned is not None:
        return profiles.get(tenant_id, pinned)
    active = [p for p in profiles.list_for_tenant(tenant_id) if p.status is ProfileStatus.ACTIVE]
    if not active:
        return None
    for profile in sorted(active, key=lambda item: item.name):
        if profile.name == "default":
            return profile
    return sorted(active, key=lambda item: item.name)[0]


def _derive_intent(
    tenant_id: str,
    kind: JobKind,
    frame_id: str,
    template: IntentTemplate | None,
    profile: TenantProfile,
    profile_name: str,
) -> DispatchIntent:
    """Fill a validated intent shape. Template overrides; the kind table fills gaps."""
    subjects = profile.subjects
    pinned = template.target if template is not None else None
    if pinned is not None:
        target = pinned
    elif subjects:
        first = sorted(subjects, key=lambda item: (item.datasource_id, item.system))[0]
        target = DispatchTarget(datasource_id=first.datasource_id, system=first.system)
    else:
        raise DispatchRejectedError(DispatchRejectReason.NO_GRANT, "profile has no subjects")
    action = (
        template.action
        if template is not None and template.action is not None
        else _KIND_ACTIONS[kind]
    )
    capability = (
        template.capability if template is not None and template.capability is not None else action
    )
    resource = (
        template.resource
        if template is not None and template.resource is not None
        else target.datasource_id
    )
    return DispatchIntent(
        tenant_id=tenant_id,
        name=f"triage-{kind.value}-{frame_id}",
        profile=profile_name,
        action=action,
        target=target,
        capability=capability,
        resource=resource,
        probe=template.probe if template is not None else None,
        not_before=template.not_before if template is not None else None,
        max_attempts=template.max_attempts
        if template is not None and template.max_attempts is not None
        else 1,
        dispatch_key=frame_id,
    )


class IntakeService:
    """Accept problems. Same content replays recorded; the submission key is the frame."""

    def __init__(
        self,
        frames: DbFrameStore,
        jobs: DbJobStore,
        profiles: ProfilePort,
        grants: GrantPort,
        run_dispatch: RunDispatchPort,
        config: IntakeConfig | None = None,
        vocabulary: VocabularyPort | None = None,
    ) -> None:
        self._frames = frames
        self._jobs = jobs
        self._profiles = profiles
        self._grants = grants
        self._run_dispatch = run_dispatch
        self._config = config or IntakeConfig()
        self._vocabulary = vocabulary

    @traced("intake.accept")
    @timed("intake.accept")
    async def accept(self, request: IntakeRequest) -> IntakeJob:
        """Frame the problem, validate one intent, triage to one job, record both rows."""
        with scoped(tenant=request.tenant_id.strip() or None):
            return await self._accept(request)

    async def _accept(self, request: IntakeRequest) -> IntakeJob:
        """Frame the problem, validate one intent, triage to one job, record both rows."""
        logger.debug(
            "intake accept requested tenant_id=%s problem_chars=%d",
            request.tenant_id,
            len(request.problem),
        )
        tenant_id = request.tenant_id.strip()
        problem = request.problem
        if not tenant_id or not problem.strip():
            logger.warning("intake accept refused tenant_id=%s reason=empty_identity", tenant_id)
            raise IntakeValidationError("tenant and problem are required")
        if len(problem) > self._config.max_problem_chars:
            logger.warning(
                "intake accept refused tenant_id=%s reason=over_limit chars=%d",
                tenant_id,
                len(problem),
            )
            raise IntakeValidationError(f"problem exceeds {self._config.max_problem_chars} chars")
        frame_id, fingerprint = fingerprint_problem(tenant_id, problem)
        submission_key = frame_id
        replayed = await self._jobs.get_by_submission_key(tenant_id, submission_key)
        if replayed is not None and replayed.disposition is JobDisposition.ACCEPTED:
            logger.info(
                "intake accept replayed tenant_id=%s job_id=%s disposition=%s",
                tenant_id,
                replayed.job_id,
                replayed.disposition.value,
            )
            return replayed
        profile = await run_blocking(
            _resolve_profile,
            self._profiles,
            tenant_id,
            request.intent.profile if request.intent is not None else None,
        )
        vocabulary_view = await self._vocabulary_view(tenant_id, profile)
        references = extract_references(problem, vocabulary_view)
        kind = resolve_kind(problem, references)
        stored_frame = await self._frames.get_by_fingerprint(tenant_id, fingerprint)
        if stored_frame is None:
            frame = ProblemFrame(
                tenant_id=tenant_id,
                frame_id=frame_id,
                version=_FRAME_VERSION,
                fingerprint=fingerprint,
                kind=kind,
                references=references,
            )
            stored_frame = await self._frames.create(frame, problem[:_EXCERPT_CHARS])
        intent, refusal = await self._validate_intent(
            tenant_id, stored_frame, request.intent, profile
        )
        profile_name, revision, vocab_tables, vocab_terms = _completed_log_fields(
            profile, vocabulary_view
        )
        if refusal is not None:
            if replayed is not None:
                return replayed
            job = await self._jobs.create(
                tenant_id=tenant_id,
                job_id=uuid.uuid4(),
                investigation_id=_mint_investigation_id(),
                frame_id=stored_frame.frame_id,
                kind=stored_frame.kind,
                disposition=JobDisposition.REJECTED,
                reason=refusal,
                duplicate_of_job_id=None,
                submission_key=submission_key,
            )
            logger.info(
                "intake accept completed tenant_id=%s frame_id=%s disposition=%s "
                "profile=%s revision=%s vocab_tables=%d vocab_terms=%d",
                tenant_id,
                stored_frame.frame_id,
                job.disposition.value,
                profile_name,
                revision,
                vocab_tables,
                vocab_terms,
            )
            return job
        assert intent is not None
        payload = intent.model_dump(mode="json")
        if replayed is not None:
            job = await self._jobs.update_to_accepted(
                tenant_id=tenant_id,
                submission_key=submission_key,
                kind=stored_frame.kind,
                reason="accepted",
                dispatch_intent=payload,
            )
        else:
            job = await self._jobs.create(
                tenant_id=tenant_id,
                job_id=uuid.uuid4(),
                investigation_id=_mint_investigation_id(),
                frame_id=stored_frame.frame_id,
                kind=stored_frame.kind,
                disposition=JobDisposition.ACCEPTED,
                reason="accepted",
                duplicate_of_job_id=None,
                submission_key=submission_key,
                dispatch_intent=payload,
            )
        await self._submit_best_effort(intent)
        logger.info(
            "intake accept completed tenant_id=%s frame_id=%s disposition=%s "
            "profile=%s revision=%s vocab_tables=%d vocab_terms=%d",
            tenant_id,
            stored_frame.frame_id,
            job.disposition.value,
            profile_name,
            revision,
            vocab_tables,
            vocab_terms,
        )
        return job

    @traced("intake.accept_batch")
    @timed("intake.accept_batch")
    async def accept_batch(self, request: BatchIntakeRequest) -> BatchIntakeResult:
        """Validate the envelope, then accept each item in order. Repeats record duplicates."""
        logger.debug(
            "intake batch requested tenant_id=%s items=%d",
            request.tenant_id,
            len(request.items),
        )
        tenant_id = request.tenant_id.strip()
        items = list(request.items)
        if not tenant_id:
            logger.warning("intake batch refused tenant_id=%s reason=empty_identity", tenant_id)
            raise IntakeValidationError("tenant is required")
        if len(items) > self._config.max_batch_items:
            logger.warning(
                "intake batch refused tenant_id=%s reason=over_limit items=%d",
                tenant_id,
                len(items),
            )
            raise IntakeValidationError(f"batch exceeds {self._config.max_batch_items} items")
        for item in items:
            if item.tenant_id.strip() != tenant_id or not item.problem.strip():
                logger.warning("intake batch refused tenant_id=%s reason=bad_item", tenant_id)
                raise IntakeValidationError(
                    "batch items must carry the envelope tenant and a problem"
                )
            if len(item.problem) > self._config.max_problem_chars:
                logger.warning(
                    "intake batch refused tenant_id=%s reason=item_over_limit chars=%d",
                    tenant_id,
                    len(item.problem),
                )
                raise IntakeValidationError(
                    f"batch item exceeds {self._config.max_problem_chars} chars"
                )
        fingerprints, _, repeats = plan_batch(tenant_id, [item.problem for item in items])
        jobs: list[IntakeJob] = []
        occurrence_counts: dict[str, int] = {}
        for index, item in enumerate(items):
            fingerprint = fingerprints[index]
            prior = occurrence_counts.get(fingerprint, 0)
            occurrence_counts[fingerprint] = prior + 1
            first = repeats.get(index)
            if first is None:
                jobs.append(await self.accept(item))
                continue
            original = jobs[first]
            dup_key = f"{original.frame_id}:dup{prior}"
            recorded = await self._jobs.get_by_submission_key(tenant_id, dup_key)
            if recorded is not None:
                jobs.append(recorded)
                continue
            jobs.append(
                await self._jobs.record_duplicate(
                    tenant_id=tenant_id,
                    job_id=uuid.uuid4(),
                    investigation_id=_mint_investigation_id(),
                    frame_id=original.frame_id,
                    kind=original.kind,
                    duplicate_of_job_id=original.job_id,
                    submission_key=dup_key,
                    reason=f"duplicate of job {original.job_id}",
                )
            )
        accepted = sum(1 for job in jobs if job.disposition is JobDisposition.ACCEPTED)
        rejected = sum(1 for job in jobs if job.disposition is JobDisposition.REJECTED)
        duplicates = sum(1 for job in jobs if job.disposition is JobDisposition.DUPLICATE)
        logger.info(
            "intake batch completed tenant_id=%s items=%d accepted=%d rejected=%d duplicates=%d",
            tenant_id,
            len(jobs),
            accepted,
            rejected,
            duplicates,
        )
        return BatchIntakeResult(tenant_id=tenant_id, jobs=tuple(jobs))

    async def _vocabulary_view(
        self, tenant_id: str, profile: TenantProfile | None
    ) -> VocabularySnapshot | None:
        """Assemble the extractor vocabulary. None means today's shape-only path."""
        if self._vocabulary is None or profile is None:
            return None
        view = await run_blocking(self._vocabulary.snapshot, tenant_id, profile)
        if len(view.terms) > self._config.max_vocabulary_terms:
            logger.warning(
                "intake accept refused tenant_id=%s reason=vocabulary_over_limit terms=%d",
                tenant_id,
                len(view.terms),
            )
            raise IntakeValidationError(
                f"vocabulary exceeds {self._config.max_vocabulary_terms} terms"
            )
        return view

    async def _validate_intent(
        self,
        tenant_id: str,
        frame: ProblemFrame,
        template: IntentTemplate | None,
        profile: TenantProfile | None,
    ) -> tuple[DispatchIntent | None, str | None]:
        """Derive one intent and validate it read-only. Returns intent or refusal reason."""
        pinned = template.profile if template is not None else None
        if profile is None:
            if pinned is None:
                reason = "dispatch refused: no_profile"
            else:
                reason = f"dispatch refused: no_profile: no profile {pinned!r}"
            logger.warning("intake accept refused tenant_id=%s reason=no_profile", tenant_id)
            return None, reason
        if profile.status is not ProfileStatus.ACTIVE:
            reason = f"dispatch refused: profile_not_active: profile {profile.name!r}"
            logger.warning(
                "intake accept refused tenant_id=%s reason=profile_not_active", tenant_id
            )
            return None, reason
        try:
            intent = _derive_intent(
                tenant_id, frame.kind, frame.frame_id, template, profile, profile.name
            )
        except DispatchRejectedError as exc:
            if exc.detail:
                reason = f"dispatch refused: {exc.reason.value}: {exc.detail}"
            else:
                reason = f"dispatch refused: {exc.reason.value}"
            logger.warning(
                "intake accept refused tenant_id=%s reason=%s",
                tenant_id,
                exc.reason.value,
                exc_info=True,
            )
            return None, reason
        verdict = await run_blocking(
            self._grants.check,
            tenant_id,
            intent.capability,
            intent.target.datasource_id,
            intent.resource,
        )
        if not verdict.allow:
            reason_name = (
                DispatchRejectReason.NO_GRANT
                if verdict.reason is GrantReason.NO_MATCH
                else DispatchRejectReason.GRANT_INVALID
            )
            reason = f"dispatch refused: {reason_name.value}: {verdict.detail}"
            logger.warning(
                "intake accept refused tenant_id=%s reason=%s grant_reason=%s",
                tenant_id,
                reason_name.value,
                verdict.reason.value,
            )
            return None, reason
        return intent, None

    async def _submit_best_effort(self, intent: DispatchIntent) -> None:
        """Submit through the seam. Failures warn; C01 owns retry."""
        try:
            result = await self._run_dispatch.submit(intent)
        except Exception:
            logger.warning(
                "intake dispatch submit failed tenant_id=%s dispatch_key=%s",
                intent.tenant_id,
                intent.dispatch_key,
                exc_info=True,
            )
            return
        logger.debug(
            "intake dispatch submitted tenant_id=%s dispatch_key=%s accepted=%s",
            intent.tenant_id,
            intent.dispatch_key,
            result.accepted,
        )


__all__ = ["IntakeService", "IntakeValidationError", "plan_batch"]
