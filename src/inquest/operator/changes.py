"""Change records. Append-only audit of what moved, digests never content.

Every profile-affecting write appends one row per changed field naming the
authorizing operator record. There is no update path: history is the log.
"""

from __future__ import annotations

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.model import ProfileChange

logger = get_logger(__name__)


@traced("operator.change.record")
@timed("operator.change.record")
def record_change(
    tenant_id: str,
    profile_name: str,
    field: str,
    old_digest: str,
    new_digest: str,
    operator_record_id: str,
    actor: str,
) -> ProfileChange:
    """Build one change record. Callers persist; nothing here touches I/O."""
    change = ProfileChange(
        tenant_id=tenant_id,
        profile_name=profile_name,
        field=field,
        old_digest=old_digest,
        new_digest=new_digest,
        operator_record_id=operator_record_id,
        actor=actor,
    )
    logger.debug(
        "profile change recorded tenant_id=%s profile=%s field=%s",
        tenant_id,
        profile_name,
        field,
    )
    return change


__all__ = ["record_change"]
