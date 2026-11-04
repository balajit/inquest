"""Intake repositories. Row mappers over checked-out sessions, tenant asserted."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.intake.model import (
    FrameReference,
    IntakeJob,
    JobDisposition,
    JobKind,
    ProblemFrame,
)
from inquest.intake.persistence.models import IntakeFrameRow, IntakeJobRow

logger = get_logger(__name__)


def _frame_to_domain(row: IntakeFrameRow) -> ProblemFrame:
    """Map one frame row. References stored as plain JSON dicts."""
    return ProblemFrame(
        tenant_id=row.tenant_id,
        frame_id=row.frame_id,
        version=row.version,
        fingerprint=row.fingerprint,
        kind=JobKind(row.kind),
        references=tuple(
            FrameReference(kind=entry["kind"], value=entry["value"])  # type: ignore[arg-type]
            for entry in row.references
        ),
    )


def _job_to_domain(row: IntakeJobRow) -> IntakeJob:
    """Map one job row. Dispatch intent stays stored, never part of the job shape."""
    return IntakeJob(
        tenant_id=row.tenant_id,
        job_id=row.id,
        investigation_id=row.investigation_id,
        frame_id=row.frame_id,
        kind=JobKind(row.kind),
        disposition=JobDisposition(row.disposition),
        reason=row.reason,
        duplicate_of_job_id=row.duplicate_of_job_id,
        submission_key=row.submission_key,
    )


class FrameRepository:
    """Frame rows keyed by fingerprint and by frame id. Tenant on every predicate."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_fingerprint(self, tenant_id: str, fingerprint: str) -> ProblemFrame | None:
        """Return the frame for one fingerprint, or None when absent."""
        result = await self._session.execute(
            select(IntakeFrameRow).where(
                IntakeFrameRow.tenant_id == tenant_id,
                IntakeFrameRow.fingerprint == fingerprint,
            )
        )
        row = result.scalars().first()
        return _frame_to_domain(row) if row is not None else None

    async def create(self, frame: ProblemFrame, excerpt: str) -> ProblemFrame:
        """Insert one frame. Existing fingerprint returns recorded (replay)."""
        existing = await self.get_by_fingerprint(frame.tenant_id, frame.fingerprint)
        if existing is not None:
            logger.debug(
                "intake frame replayed tenant_id=%s frame_id=%s",
                frame.tenant_id,
                existing.frame_id,
            )
            return existing
        self._session.add(
            IntakeFrameRow(
                tenant_id=frame.tenant_id,
                frame_id=frame.frame_id,
                version=frame.version,
                fingerprint=frame.fingerprint,
                kind=frame.kind.value,
                references=[{"kind": ref.kind, "value": ref.value} for ref in frame.references],
                problem_excerpt=excerpt,
            )
        )
        await self._session.flush()
        logger.debug(
            "intake frame recorded tenant_id=%s frame_id=%s refs=%d",
            frame.tenant_id,
            frame.frame_id,
            len(frame.references),
        )
        return frame


class JobRepository:
    """Job rows keyed by derived submission key and by frame. Tenant on every predicate."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_submission_key(self, tenant_id: str, submission_key: str) -> IntakeJob | None:
        """Return one recorded job, or None. Powers content-derived replay."""
        result = await self._session.execute(
            select(IntakeJobRow).where(
                IntakeJobRow.tenant_id == tenant_id,
                IntakeJobRow.submission_key == submission_key,
            )
        )
        row = result.scalars().first()
        return _job_to_domain(row) if row is not None else None

    async def list_for_frame(self, tenant_id: str, frame_id: str) -> list[IntakeJob]:
        """Jobs for one frame in creation order. Tenant predicate on every row."""
        result = await self._session.execute(
            select(IntakeJobRow)
            .where(
                IntakeJobRow.tenant_id == tenant_id,
                IntakeJobRow.frame_id == frame_id,
            )
            .order_by(IntakeJobRow.created_at, IntakeJobRow.id)
        )
        return [_job_to_domain(row) for row in result.scalars().all()]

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
        """Insert one job. Existing submission key returns recorded (replay)."""
        existing = await self.get_by_submission_key(tenant_id, submission_key)
        if existing is not None:
            logger.debug(
                "intake job replayed tenant_id=%s job_id=%s",
                tenant_id,
                existing.job_id,
            )
            return existing
        self._session.add(
            IntakeJobRow(
                id=job_id,
                tenant_id=tenant_id,
                investigation_id=investigation_id,
                frame_id=frame_id,
                kind=kind.value,
                disposition=disposition.value,
                reason=reason,
                duplicate_of_job_id=duplicate_of_job_id,
                submission_key=submission_key,
                dispatch_intent=dispatch_intent,
            )
        )
        await self._session.flush()
        logger.debug(
            "intake job recorded tenant_id=%s job_id=%s disposition=%s",
            tenant_id,
            job_id,
            disposition.value,
        )
        return IntakeJob(
            tenant_id=tenant_id,
            job_id=job_id,
            investigation_id=investigation_id,
            frame_id=frame_id,
            kind=kind,
            disposition=disposition,
            reason=reason,
            duplicate_of_job_id=duplicate_of_job_id,
            submission_key=submission_key,
        )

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
        """Insert one duplicate verdict. Existing dup key returns recorded (replay)."""
        return await self.create(
            tenant_id=tenant_id,
            job_id=job_id,
            investigation_id=investigation_id,
            frame_id=frame_id,
            kind=kind,
            disposition=JobDisposition.DUPLICATE,
            reason=reason,
            duplicate_of_job_id=duplicate_of_job_id,
            submission_key=submission_key,
        )

    async def update_to_accepted(
        self,
        tenant_id: str,
        submission_key: str,
        kind: JobKind,
        reason: str,
        dispatch_intent: dict[str, object],
    ) -> IntakeJob:
        """Flip one recorded job to accepted with its validated intent, same row."""
        result = await self._session.execute(
            select(IntakeJobRow).where(
                IntakeJobRow.tenant_id == tenant_id,
                IntakeJobRow.submission_key == submission_key,
            )
        )
        row = result.scalars().first()
        if row is None:
            raise ValueError(f"no job for tenant {tenant_id!r} and submission key")
        row.kind = kind.value
        row.disposition = JobDisposition.ACCEPTED.value
        row.reason = reason
        row.duplicate_of_job_id = None
        row.dispatch_intent = dispatch_intent
        await self._session.flush()
        logger.debug(
            "intake job accepted tenant_id=%s job_id=%s",
            tenant_id,
            row.id,
        )
        return _job_to_domain(row)


__all__ = ["FrameRepository", "JobRepository"]
