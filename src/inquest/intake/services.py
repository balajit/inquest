"""Intake service builders. Composition root wiring lives here."""

from __future__ import annotations

from inquest.evidence.model import EvidenceGatewayPort
from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import EnginePool
from inquest.intake.accept import IntakeService
from inquest.intake.config import IntakeConfig
from inquest.intake.lookup import RunLookupService
from inquest.intake.model import ClaimSourcePort, RunDispatchPort
from inquest.intake.persistence.stores import DbFrameStore, DbJobStore
from inquest.intake.vocabulary import VocabularyPort, VocabularyService
from inquest.profiles.grants import GrantPort
from inquest.profiles.model import ProfilePort
from inquest.runtime.db import CatalogSnapshotPort

logger = get_logger(__name__)


def build_intake_services(
    claims: ClaimSourcePort,
    evidence: EvidenceGatewayPort,
) -> RunLookupService:
    """Build the run-lookup service over live claims and evidence ports."""
    service = RunLookupService(claims=claims, evidence=evidence)
    logger.info("intake services built services=run-lookup")
    return service


def build_vocabulary_service(snapshots: CatalogSnapshotPort) -> VocabularyService:
    """Build the vocabulary service over stored catalog snapshots."""
    service = VocabularyService(snapshots=snapshots)
    logger.info("intake services built services=vocabulary")
    return service


def build_intake_accept_service(
    pool: EnginePool,
    profiles: ProfilePort,
    grants: GrantPort,
    run_dispatch: RunDispatchPort,
    config: IntakeConfig | None = None,
    vocabulary: VocabularyPort | None = None,
) -> IntakeService:
    """Build the accept service over DB-backed frame and job stores."""
    service = IntakeService(
        frames=DbFrameStore(pool),
        jobs=DbJobStore(pool),
        profiles=profiles,
        grants=grants,
        run_dispatch=run_dispatch,
        config=config or IntakeConfig(),
        vocabulary=vocabulary,
    )
    logger.info("intake services built services=accept")
    return service


__all__ = [
    "build_intake_accept_service",
    "build_intake_services",
    "build_vocabulary_service",
]
