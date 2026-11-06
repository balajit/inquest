"""Operator service builders. Composition root wiring lives here."""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import EnginePool
from inquest.operator.config import OperatorConfig
from inquest.operator.persistence.stores import (
    DbApplicationStore,
    DbChangeStore,
    DbCredentialStore,
    DbMembershipStore,
    DbOperatorRecordStore,
    DbOperatorStore,
    DbTenantStore,
    DbUserStore,
)

logger = get_logger(__name__)


def build_operator_services(
    pool: EnginePool, config: OperatorConfig | None = None
) -> tuple[
    DbTenantStore,
    DbUserStore,
    DbMembershipStore,
    DbOperatorStore,
    DbOperatorRecordStore,
    DbApplicationStore,
    DbCredentialStore,
    DbChangeStore,
]:
    """Build the operator stores over one shared engine pool."""
    _ = config or OperatorConfig()
    stores = (
        DbTenantStore(pool),
        DbUserStore(pool),
        DbMembershipStore(pool),
        DbOperatorStore(pool),
        DbOperatorRecordStore(pool),
        DbApplicationStore(pool),
        DbCredentialStore(pool),
        DbChangeStore(pool),
    )
    logger.info("operator services built count=%d", len(stores))
    return stores


__all__ = ["build_operator_services"]
