"""C11 service builders. One builder per component; services grow per step."""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import EnginePool
from inquest.profiles.advisory import AdvisoryService
from inquest.profiles.dispatch import DispatchService
from inquest.profiles.grants import GrantService
from inquest.profiles.model import ProfileService
from inquest.profiles.persistence.stores import (
    DbAdvisoryStore,
    DbDispatchStore,
    DbGrantStore,
    DbProfileStore,
)

logger = get_logger(__name__)


def build_profile_services() -> tuple[
    ProfileService, GrantService, DispatchService, AdvisoryService
]:
    """Build the C11 services. Advisory attaches against stored profiles."""
    logger.info("profile services built services=profiles,grants,dispatch,advisory")
    profiles = ProfileService()
    grants = GrantService()
    return profiles, grants, DispatchService(profiles, grants), AdvisoryService(profiles)


def build_db_profile_services(
    pool: EnginePool,
) -> tuple[DbProfileStore, DbGrantStore, DbDispatchStore, DbAdvisoryStore]:
    """Build database-backed C11 services sharing one engine pool."""
    logger.info("db profile services built services=profiles,grants,dispatch,advisory")
    return (
        DbProfileStore(pool),
        DbGrantStore(pool),
        DbDispatchStore(pool),
        DbAdvisoryStore(pool),
    )
