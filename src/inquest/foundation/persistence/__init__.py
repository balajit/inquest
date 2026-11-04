"""Persistence base: pooled engines, session factory, RLS, outbox, chains."""

from inquest.foundation.persistence.config import DatabaseName, PersistenceConfig
from inquest.foundation.persistence.core.base import InvestigationsBase, MetadataBase
from inquest.foundation.persistence.core.envelope import OutboxEnvelope
from inquest.foundation.persistence.core.outbox import InvestigationsOutbox, MetadataOutbox
from inquest.foundation.persistence.core.pool import EnginePool, get_pool, init_pool, reset_pool
from inquest.foundation.persistence.core.rls import SET_TENANT_SQL, set_tenant

__all__ = [
    "DatabaseName",
    "EnginePool",
    "InvestigationsBase",
    "InvestigationsOutbox",
    "MetadataBase",
    "MetadataOutbox",
    "OutboxEnvelope",
    "PersistenceConfig",
    "SET_TENANT_SQL",
    "get_pool",
    "init_pool",
    "reset_pool",
    "set_tenant",
]
