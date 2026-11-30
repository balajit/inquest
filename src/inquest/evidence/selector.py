"""Provider selection. Pure order policy; Wave C adds cost and health signals."""

from __future__ import annotations

from inquest.evidence.model import EvidenceSource
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

DEFAULT_ORDER: tuple[EvidenceSource, ...] = (
    EvidenceSource.CODE,
    EvidenceSource.TABLE,
    EvidenceSource.CATALOG,
    EvidenceSource.CONFIG,
    EvidenceSource.LOG,
    EvidenceSource.ROW,
)
"""Static families first, then live systems, diagnostic rows last. Rationale:
pinned checkouts, catalogs, and config snapshots answer deterministically
and cheaply; live search runs next; diagnostic SQL depends on catalog plus
terms, so it fans out last."""


@traced("evidence.select_sources")
@timed("evidence.select_sources")
def select_sources(
    requested: tuple[EvidenceSource, ...] | None,
) -> tuple[EvidenceSource, ...]:
    """Resolve the consult order. Requested order wins, deduped; None takes the default."""
    logger.debug(
        "source selection requested requested=%s",
        ",".join(sorted(s.value for s in requested)) if requested is not None else "default",
    )
    if requested is None:
        return DEFAULT_ORDER
    return tuple(dict.fromkeys(requested))


__all__ = ["DEFAULT_ORDER", "select_sources"]
