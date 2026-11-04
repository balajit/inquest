"""C11 persistence surface. Models, repositories, bridges, and DB-backed ports."""

from inquest.profiles.persistence.bridge import run_await, shutdown_bridge
from inquest.profiles.persistence.models import (
    AdvisoryInputRow,
    CapabilityGrantRow,
    DispatchIntentRow,
    ProbeDefinitionRow,
    ProbeRunRow,
    TenantProfileRow,
)
from inquest.profiles.persistence.repositories import (
    AdvisoryRepository,
    DispatchIntentRepository,
    GrantRepository,
    ProbeDefinitionRepository,
    ProbeRunRepository,
    TenantProfileRepository,
)
from inquest.profiles.persistence.stores import (
    DbAdvisoryStore,
    DbDispatchStore,
    DbGrantStore,
    DbProfileStore,
)

__all__ = [
    "AdvisoryInputRow",
    "AdvisoryRepository",
    "CapabilityGrantRow",
    "DbAdvisoryStore",
    "DbDispatchStore",
    "DbGrantStore",
    "DbProfileStore",
    "DispatchIntentRepository",
    "DispatchIntentRow",
    "GrantRepository",
    "ProbeDefinitionRepository",
    "ProbeDefinitionRow",
    "ProbeRunRepository",
    "ProbeRunRow",
    "TenantProfileRepository",
    "TenantProfileRow",
    "run_await",
    "shutdown_bridge",
]
