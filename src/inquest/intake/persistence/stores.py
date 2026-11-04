"""Intake stores over native async sessions. Repositories take sessions, never engines."""

from __future__ import annotations

import uuid

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced
from inquest.intake.model import IntakeJob, JobDisposition, JobKind, ProblemFrame
from inquest.intake.persistence.repositories import FrameRepository, JobRepository

logger = get_logger(__name__)


class DbFrameStore:
    """Frame rows backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("intake.store.frame.get")
    @timed("intake.store.frame.get")
    async def get_by_fingerprint(self, tenant_id: str, fingerprint: str) -> ProblemFrame | None:
        """Return one recorded frame, or None. Powers frame reuse."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await FrameRepository(session).get_by_fingerprint(tenant_id, fingerprint)

    @traced("intake.store.frame.create")
    @timed("intake.store.frame.create")
    async def create(self, frame: ProblemFrame, excerpt: str) -> ProblemFrame:
        """Insert one frame; replay returns recorded. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await FrameRepository(session).create(frame, excerpt)
            await session.commit()
            return stored


class DbJobStore:
    """Job rows backed by the investigations database."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("intake.store.job.get")
    @timed("intake.store.job.get")
    async def get_by_submission_key(self, tenant_id: str, submission_key: str) -> IntakeJob | None:
        """Return one recorded job, or None. Powers content-derived replay."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await JobRepository(session).get_by_submission_key(tenant_id, submission_key)

    @traced("intake.store.job.list")
    @timed("intake.store.job.list")
    async def list_for_frame(self, tenant_id: str, frame_id: str) -> list[IntakeJob]:
        """Jobs for one frame in creation order."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            return await JobRepository(session).list_for_frame(tenant_id, frame_id)

    @traced("intake.store.job.create")
    @timed("intake.store.job.create")
    async def create(
        self,
        *,
        tenant_id: str,
        job_id: uuid.UUID,
        investigation_id: str,
        frame_id: str,
        kind: JobKind,
        disposition: JobDisposition,
        reason: str,
        duplicate_of_job_id: uuid.UUID | None,
        submission_key: str,
        dispatch_intent: dict[str, object] | None = None,
    ) -> IntakeJob:
        """Insert one job; replay returns recorded. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await JobRepository(session).create(
                tenant_id=tenant_id,
                job_id=job_id,
                investigation_id=investigation_id,
                frame_id=frame_id,
                kind=kind,
                disposition=disposition,
                reason=reason,
                duplicate_of_job_id=duplicate_of_job_id,
                submission_key=submission_key,
                dispatch_intent=dispatch_intent,
            )
            await session.commit()
            logger.info(
                "intake job stored tenant_id=%s job_id=%s disposition=%s",
                stored.tenant_id,
                stored.job_id,
                stored.disposition.value,
            )
            return stored

    @traced("intake.store.job.duplicate")
    @timed("intake.store.job.duplicate")
    async def record_duplicate(
        self,
        *,
        tenant_id: str,
        job_id: uuid.UUID,
        investigation_id: str,
        frame_id: str,
        kind: JobKind,
        duplicate_of_job_id: uuid.UUID,
        submission_key: str,
        reason: str,
    ) -> IntakeJob:
        """Insert one duplicate verdict; replay returns recorded. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await JobRepository(session).record_duplicate(
                tenant_id=tenant_id,
                job_id=job_id,
                investigation_id=investigation_id,
                frame_id=frame_id,
                kind=kind,
                duplicate_of_job_id=duplicate_of_job_id,
                submission_key=submission_key,
                reason=reason,
            )
            await session.commit()
            logger.info(
                "intake job stored tenant_id=%s job_id=%s disposition=%s",
                stored.tenant_id,
                stored.job_id,
                stored.disposition.value,
            )
            return stored

    @traced("intake.store.job.accept")
    @timed("intake.store.job.accept")
    async def update_to_accepted(
        self,
        tenant_id: str,
        submission_key: str,
        kind: JobKind,
        reason: str,
        dispatch_intent: dict[str, object],
    ) -> IntakeJob:
        """Flip one recorded job to accepted with its intent. Commits before returning."""
        async with self._pool.session(DatabaseName.INVESTIGATIONS) as session:
            stored = await JobRepository(session).update_to_accepted(
                tenant_id=tenant_id,
                submission_key=submission_key,
                kind=kind,
                reason=reason,
                dispatch_intent=dispatch_intent,
            )
            await session.commit()
            logger.info(
                "intake job stored tenant_id=%s job_id=%s disposition=%s",
                stored.tenant_id,
                stored.job_id,
                stored.disposition.value,
            )
            return stored


__all__ = ["DbFrameStore", "DbJobStore"]
