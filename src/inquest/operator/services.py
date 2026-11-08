"""Operator service builders. Composition root wiring lives here."""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import EnginePool
from inquest.foundation.secrets.bao import BaoKvClient
from inquest.operator.bao_credentials import BaoCredentialStore
from inquest.operator.config import OperatorConfig
from inquest.operator.credentials import CredentialStorePort
from inquest.operator.persistence.stores import (
    DbApplicationStore,
    DbCandidateStore,
    DbChangeStore,
    DbCredentialStore,
    DbDatasourceCatalogStore,
    DbMembershipStore,
    DbOperatorRecordStore,
    DbOperatorStore,
    DbTenantStore,
    DbUserStore,
)

logger = get_logger(__name__)


def build_operator_services(
    pool: EnginePool, config: OperatorConfig | None = None, bao: BaoKvClient | None = None
) -> tuple[
    DbTenantStore,
    DbUserStore,
    DbMembershipStore,
    DbOperatorStore,
    DbOperatorRecordStore,
    DbApplicationStore,
    DbCandidateStore,
    CredentialStorePort,
    DbDatasourceCatalogStore,
    DbChangeStore,
]:
    """Build the operator stores over one shared engine pool.

    With a Bao client, db-provider credentials route to Bao KV (PG holds only
    sealed path pointers); without one, every credential stays in PG rows.
    """
    _ = config or OperatorConfig()
    db_credentials = DbCredentialStore(pool)
    credentials: CredentialStorePort = (
        BaoCredentialStore(db_credentials, bao) if bao is not None else db_credentials
    )
    stores = (
        DbTenantStore(pool),
        DbUserStore(pool),
        DbMembershipStore(pool),
        DbOperatorStore(pool),
        DbOperatorRecordStore(pool),
        DbApplicationStore(pool),
        DbCandidateStore(pool),
        credentials,
        DbDatasourceCatalogStore(pool),
        DbChangeStore(pool),
    )
    logger.info("operator services built count=%d", len(stores))
    return stores


__all__ = ["build_operator_services"]
