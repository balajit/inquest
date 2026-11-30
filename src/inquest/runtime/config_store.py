"""Config snapshot port. Merged redacted configs with golden pins and TTL.

Capture merges checkout config documents through order_configs/merge_configs
(redaction enforced before persistence — raw secrets never reach the table),
fingerprints the canonical entries, and puts or touches on the
(tenant, scope, fingerprint) key. Golden is a per-scope pin set only by
explicit promotion; diffs carry value digests and mask secret-shaped values.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.resources import (
    CodeConfigDocument,
    ConfigEntry,
    merge_configs,
    order_configs,
    parse_properties,
    parse_yaml,
    redact_value,
)

CONFIG_SNAPSHOT_TTL_DAYS = 90
MAX_CONFIG_ENTRIES = 2000


class ConfigSnapshotError(ValueError):
    """Invalid config snapshot shape or unknown fingerprint. Fails closed."""


class StoredConfigSnapshot(BaseModel):
    """One persisted config capture. Storage seam shape, never a request envelope."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    scope: str = Field(min_length=1, description="Datasource or repo scope the capture covers.")
    fingerprint: str = Field(min_length=1, description="Canonical merged-entry sha256.")
    entries: tuple[ConfigEntry, ...] = Field(default=())
    entry_count: int = Field(default=0, ge=0)
    digests: dict[str, str] = Field(
        default_factory=dict,
        description="sha256 per key over the RAW value. One-way: rotations flip "
        "the digest while the value stays masked in entries.",
    )
    is_golden: bool = Field(default=False, description="Explicitly approved pin for the scope.")
    captured_at: datetime
    expires_at: datetime | None = Field(
        default=None, description="captured_at plus TTL; None means no expiry."
    )
    checked_at: datetime


class ConfigFlip(BaseModel):
    """One key that differs between two snapshots. Values mask secrets."""

    model_config = ConfigDict(frozen=True)

    key: str = Field(min_length=1)
    old_digest: str | None = Field(
        default=None, description="sha256 of the old value; None when the key is added."
    )
    new_digest: str | None = Field(
        default=None, description="sha256 of the new value; None when the key is removed."
    )
    old_value: str | None = Field(
        default=None, description="Old value; None for added keys and secret-shaped keys."
    )
    new_value: str | None = Field(
        default=None, description="New value; None for removed keys and secret-shaped keys."
    )


class ConfigDiff(BaseModel):
    """Flipped keys between two snapshots, ordered by key. Digests always; values masked."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    old_fingerprint: str = Field(min_length=1)
    new_fingerprint: str = Field(min_length=1)
    flips: tuple[ConfigFlip, ...] = Field(default=())


def _value_digest(value: str) -> str:
    """sha256 of one raw value. Values never leave the row; digests travel.

    One-way for high-entropy values; low-entropy secrets are theoretically
    brute-forceable from the digest, so digests prove rotation, never identity.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def config_fingerprint(digests: dict[str, str]) -> str:
    """Canonical fingerprint over sorted (key, raw-value digest) pairs.

    Digests feed the hash, never raw values: the fingerprint proves shape
    without recalling secrets, while secret rotations still flip it (their
    digests change even though the stored values stay masked).
    """
    canonical = [[key, digests[key]] for key in sorted(digests)]
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def diff_configs(old: StoredConfigSnapshot, new: StoredConfigSnapshot) -> ConfigDiff:
    """Pure flip list between two snapshots. Secret-shaped values stay masked.

    Flip detection runs on the raw-value digests, so secret rotations appear
    as flipped keys with digests but no values; non-secret flips carry values.
    """
    old_entries = {entry.key: entry.value for entry in old.entries}
    new_entries = {entry.key: entry.value for entry in new.entries}
    flips: list[ConfigFlip] = []
    for key in sorted(set(old.digests) | set(new.digests)):
        if old.digests.get(key) == new.digests.get(key):
            continue
        secret = redact_value(key, "__probe__") == "***"
        flips.append(
            ConfigFlip(
                key=key,
                old_digest=old.digests.get(key),
                new_digest=new.digests.get(key),
                old_value=None if secret or key not in old_entries else old_entries[key],
                new_value=None if secret or key not in new_entries else new_entries[key],
            )
        )
    return ConfigDiff(
        tenant_id=new.tenant_id,
        scope=new.scope,
        old_fingerprint=old.fingerprint,
        new_fingerprint=new.fingerprint,
        flips=tuple(flips),
    )


@runtime_checkable
class ConfigSnapshotPort(Protocol):
    """Merged config captures with golden pins. One row per (tenant, scope, fingerprint).

    Sync methods serve sync callers; async twins serve async callers on
    their own loop. Async callers must never bridge through the sync
    methods: pooled connections are loop-bound, and a bridge hop onto a
    foreign loop fails closed at the driver.
    """

    def capture(
        self,
        tenant_id: str,
        scope: str,
        documents: tuple[CodeConfigDocument, ...],
        *,
        taken_at: datetime | None = None,
    ) -> StoredConfigSnapshot:
        """Merge, redact, fingerprint, and put-or-touch. Resubmissions touch."""
        ...

    def get(
        self, tenant_id: str, scope: str, fingerprint: str | None = None
    ) -> StoredConfigSnapshot | None:
        """Golden pin when set, else newest; exact fingerprint when given."""
        ...

    def diff(
        self, tenant_id: str, scope: str, old_fingerprint: str, new_fingerprint: str
    ) -> ConfigDiff:
        """Flip list between two captures. Unknown fingerprints raise."""
        ...

    def promote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        """Pin one fingerprint golden for the scope. False when absent."""
        ...

    async def acapture(
        self,
        tenant_id: str,
        scope: str,
        documents: tuple[CodeConfigDocument, ...],
        *,
        taken_at: datetime | None = None,
    ) -> StoredConfigSnapshot:
        """Async twin of capture, for callers already on a loop."""
        ...

    async def aget(
        self, tenant_id: str, scope: str, fingerprint: str | None = None
    ) -> StoredConfigSnapshot | None:
        """Async twin of get, for callers already on a loop."""
        ...

    async def adiff(
        self, tenant_id: str, scope: str, old_fingerprint: str, new_fingerprint: str
    ) -> ConfigDiff:
        """Async twin of diff, for callers already on a loop."""
        ...

    async def apromote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        """Async twin of promote, for callers already on a loop."""
        ...


def _raw_values(
    ordered: tuple[CodeConfigDocument, ...],
) -> dict[str, str]:
    """Raw value per key in merge precedence. Mirrors merge_configs pairing.

    Same document order, same last-write-wins, same pair extraction — but no
    redaction, so fingerprints and flip digests see secret rotations. Raw
    values never persist: only their one-way digests leave this function.
    Formatting-only edits are invisible on purpose: the fingerprint pins
    merged meaning, not file bytes.
    """
    merged: dict[str, str] = {}
    for document in ordered:
        if document.path.endswith((".yaml", ".yml")):
            pairs = [
                (key, "" if value is None else str(value))
                for key, value in parse_yaml(document.text)
            ]
        else:
            pairs = [(key, value) for key, value, _ in parse_properties(document.text)]
        for key, value in pairs:
            merged[key] = value
    return merged


def build_snapshot(
    tenant_id: str,
    scope: str,
    documents: tuple[CodeConfigDocument, ...],
    taken_at: datetime | None = None,
) -> StoredConfigSnapshot:
    """Merge plus redact plus fingerprint. Pure; persistence lives in the store."""
    if not tenant_id or not scope:
        raise ConfigSnapshotError("config capture needs tenant_id and scope")
    ordered = order_configs(documents)
    merged = merge_configs(ordered)
    if len(merged) > MAX_CONFIG_ENTRIES:
        raise ConfigSnapshotError(
            f"config capture exceeds {MAX_CONFIG_ENTRIES} entries: {len(merged)}"
        )
    for entry in merged:
        if entry.value != redact_value(entry.key, entry.value):
            raise ConfigSnapshotError(f"unredacted value reached capture: {entry.key}")
    raw = _raw_values(ordered)
    digests = {key: _value_digest(value) for key, value in raw.items()}
    if set(digests) != {entry.key for entry in merged}:
        raise ConfigSnapshotError("raw pairing diverged from merged entries")
    taken = taken_at or datetime.now(UTC)
    return StoredConfigSnapshot(
        tenant_id=tenant_id,
        scope=scope,
        fingerprint=config_fingerprint(digests),
        entries=merged,
        entry_count=len(merged),
        digests=digests,
        captured_at=taken,
        expires_at=taken + timedelta(days=CONFIG_SNAPSHOT_TTL_DAYS),
        checked_at=taken,
    )


__all__ = [
    "CONFIG_SNAPSHOT_TTL_DAYS",
    "MAX_CONFIG_ENTRIES",
    "ConfigDiff",
    "ConfigFlip",
    "ConfigSnapshotError",
    "ConfigSnapshotPort",
    "StoredConfigSnapshot",
    "build_snapshot",
    "config_fingerprint",
    "diff_configs",
]
