"""Spring config selection plus merging. Profiles select, remote outranks local.

Base documents always apply; profile documents apply only when their
profile is active. The merged view carries per-key provenance (source file
plus profile) through ConfigEntry. A config-server overlay, when supplied,
wins over every local file: remote outranks local, and the entry says so.
"""

from __future__ import annotations

from collections.abc import Mapping

from inquest.code_intel.resources import (
    CodeConfigDocument,
    ConfigEntry,
    merge_configs,
    order_configs,
    redact_value,
)
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


@traced("code.spring.combine")
@timed("code.spring.combine")
def combine_configs(
    documents: tuple[CodeConfigDocument, ...],
    active_profiles: tuple[str, ...] = (),
    remote: Mapping[str, str] | None = None,
    remote_source: str = "",
) -> tuple[ConfigEntry, ...]:
    """Merge base plus active-profile documents, then the remote overlay.

    Active profiles must match exactly (prod selects application-prod, not
    application-production). Remote entries carry remote_source as their
    source path and the first active profile (or empty) as their profile.
    """
    logger.debug(
        "spring combine requested documents=%d profiles=%d has_remote=%s",
        len(documents),
        len(active_profiles),
        bool(remote),
    )
    active = {profile.strip() for profile in active_profiles if profile.strip()}
    selected = [
        document for document in documents if not document.profile or document.profile in active
    ]
    merged = list(merge_configs(order_configs(tuple(selected))))
    if remote:
        profile = next(iter(active_profiles), "")
        source = remote_source or "config-server"
        by_key = {entry.key: entry for entry in merged}
        for key in sorted(remote):
            by_key[key] = ConfigEntry(
                key=key,
                value=redact_value(key, remote[key]),
                source_path=source,
                profile=profile,
                line=None,
            )
        merged = [by_key[key] for key in sorted(by_key)]
    logger.debug(
        "spring combine merged entries=%d from=%d",
        len(merged),
        len(selected),
    )
    return tuple(merged)


def config_value(entries: tuple[ConfigEntry, ...], key: str) -> str:
    """One merged value by key. Empty when the key is absent."""
    for entry in entries:
        if entry.key == key:
            return entry.value
    return ""


__all__ = ["combine_configs", "config_value"]
