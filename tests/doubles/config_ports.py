"""Config snapshot port fakes for consumer tests. Delegating, never diverging."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime

import pytest

from inquest.code_intel.resources import CodeConfigDocument
from inquest.runtime.config_store import (
    ConfigDiff,
    ConfigSnapshotError,
    ConfigSnapshotPort,
    StoredConfigSnapshot,
    build_snapshot,
    diff_configs,
)


class ScriptedConfigSnapshots:
    """ConfigSnapshotPort fake. One row per (tenant, scope, fingerprint), in memory."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], StoredConfigSnapshot] = {}

    def _key(self, tenant_id: str, scope: str, fingerprint: str) -> tuple[str, str, str]:
        return (tenant_id, scope, fingerprint)

    def capture(
        self,
        tenant_id: str,
        scope: str,
        documents: tuple[CodeConfigDocument, ...],
        *,
        taken_at: datetime | None = None,
    ) -> StoredConfigSnapshot:
        """Merge plus put-or-touch with the same pure builder as the store."""
        snapshot = build_snapshot(tenant_id, scope, documents, taken_at)
        existing = self._rows.get(self._key(tenant_id, scope, snapshot.fingerprint))
        if existing is not None:
            touched = existing.model_copy(
                update={
                    "checked_at": snapshot.checked_at,
                    "expires_at": snapshot.expires_at,
                }
            )
            self._rows[self._key(tenant_id, scope, snapshot.fingerprint)] = touched
            return touched
        self._rows[self._key(tenant_id, scope, snapshot.fingerprint)] = snapshot
        return snapshot

    def get(
        self, tenant_id: str, scope: str, fingerprint: str | None = None
    ) -> StoredConfigSnapshot | None:
        """Golden pin when set, else newest; exact fingerprint when given."""
        if fingerprint is not None:
            return self._rows.get(self._key(tenant_id, scope, fingerprint))
        scoped = [
            snapshot
            for (tenant, name, _), snapshot in self._rows.items()
            if tenant == tenant_id and name == scope
        ]
        for snapshot in scoped:
            if snapshot.is_golden:
                return snapshot
        ordered = sorted(scoped, key=lambda snapshot: snapshot.captured_at, reverse=True)
        return ordered[0] if ordered else None

    def diff(
        self, tenant_id: str, scope: str, old_fingerprint: str, new_fingerprint: str
    ) -> ConfigDiff:
        """Flip list between two captures. Unknown fingerprints raise."""
        from inquest.runtime.config_store import ConfigSnapshotError

        old = self.get(tenant_id, scope, old_fingerprint)
        new = self.get(tenant_id, scope, new_fingerprint)
        if old is None or new is None:
            missing = old_fingerprint if old is None else new_fingerprint
            raise ConfigSnapshotError(f"unknown config snapshot fingerprint={missing[:12]}")
        return diff_configs(old, new)

    def promote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        """Pin one fingerprint golden, clearing the scope's old pin."""
        if self._key(tenant_id, scope, fingerprint) not in self._rows:
            return False
        for key, snapshot in list(self._rows.items()):
            tenant, name, _ = key
            if tenant == tenant_id and name == scope:
                self._rows[key] = snapshot.model_copy(update={"is_golden": key[2] == fingerprint})
        return True

    async def acapture(
        self,
        tenant_id: str,
        scope: str,
        documents: tuple[CodeConfigDocument, ...],
        *,
        taken_at: datetime | None = None,
    ) -> StoredConfigSnapshot:
        """Async twin of capture; the map needs no bridge."""
        return self.capture(tenant_id, scope, documents, taken_at=taken_at)

    async def aget(
        self, tenant_id: str, scope: str, fingerprint: str | None = None
    ) -> StoredConfigSnapshot | None:
        """Async twin of get; the map needs no bridge."""
        return self.get(tenant_id, scope, fingerprint)

    async def adiff(
        self, tenant_id: str, scope: str, old_fingerprint: str, new_fingerprint: str
    ) -> ConfigDiff:
        """Async twin of diff; the map needs no bridge."""
        return self.diff(tenant_id, scope, old_fingerprint, new_fingerprint)

    async def apromote(self, tenant_id: str, scope: str, fingerprint: str) -> bool:
        """Async twin of promote; the map needs no bridge."""
        return self.promote(tenant_id, scope, fingerprint)


def assert_config_snapshot_port_contract(make: Callable[[], ConfigSnapshotPort]) -> None:
    """Shared config snapshot seam: captures round-trip per tenant with golden pins."""
    port = make()
    assert isinstance(port, ConfigSnapshotPort)
    assert port.get("t", "shop") is None
    assert port.promote("t", "shop", "missing") is False

    docs = (
        CodeConfigDocument(
            path="application.yaml",
            text="server:\n  port: 8080\ndb:\n  password: s3cret\n",
        ),
    )
    first = port.capture("t", "shop", docs)
    assert first.entry_count == 2
    by_key = {entry.key: entry.value for entry in first.entries}
    # P0: secret-shaped values never reach the stored row in raw form.
    assert by_key == {"db.password": "***", "server.port": "8080"}
    assert first.is_golden is False
    assert port.get("t", "shop") == first
    assert port.get("other", "shop") is None

    # Resubmission touches instead of duplicating: same fingerprint, no second row.
    resubmitted = port.capture("t", "shop", docs)
    assert resubmitted.fingerprint == first.fingerprint
    assert resubmitted.checked_at >= first.checked_at
    first = resubmitted

    changed = (
        CodeConfigDocument(
            path="application.yaml",
            text="server:\n  port: 9090\ndb:\n  password: s3cret\n",
        ),
    )
    second = port.capture("t", "shop", changed)
    assert second.fingerprint != first.fingerprint
    assert second.is_golden is False
    # Newest provisional serves until promotion pins the golden.
    assert port.get("t", "shop") == second
    assert port.promote("t", "shop", first.fingerprint) is True
    assert port.get("t", "shop") == first.model_copy(update={"is_golden": True})
    assert port.promote("t", "shop", second.fingerprint) is True
    assert port.get("t", "shop") == second.model_copy(update={"is_golden": True})

    deal = port.diff("t", "shop", first.fingerprint, second.fingerprint)
    assert deal.old_fingerprint == first.fingerprint
    assert deal.new_fingerprint == second.fingerprint
    assert [flip.key for flip in deal.flips] == ["server.port"]
    flip = deal.flips[0]
    assert flip.old_value == "8080" and flip.new_value == "9090"
    assert flip.old_digest != flip.new_digest

    secret_flip_docs = (
        CodeConfigDocument(
            path="application.yaml",
            text="server:\n  port: 9090\ndb:\n  password: n3w-s3cret\n",
        ),
    )
    third = port.capture("t", "shop", secret_flip_docs)
    assert third.fingerprint != second.fingerprint
    masked = port.diff("t", "shop", second.fingerprint, third.fingerprint)
    assert [flip.key for flip in masked.flips] == ["db.password"]
    assert masked.flips[0].old_value is None and masked.flips[0].new_value is None
    assert masked.flips[0].old_digest != masked.flips[0].new_digest
    # Digests ride the row; raw secret values never do.
    assert set(third.digests) == {"db.password", "server.port"}
    assert third.digests["db.password"] != second.digests["db.password"]
    assert third.digests["server.port"] == second.digests["server.port"]
    assert "n3w-s3cret" not in third.model_dump_json()
    assert "s3cret" not in third.model_dump_json()

    with pytest.raises(ConfigSnapshotError):
        port.diff("t", "shop", first.fingerprint, "missing")

    async def _async_round_trip() -> None:
        assert await port.aget("t", "shop") == second.model_copy(update={"is_golden": True})
        assert await port.aget("other", "shop") is None
        assert await port.apromote("t", "shop", first.fingerprint) is True
        assert await port.aget("t", "shop") == first.model_copy(update={"is_golden": True})
        assert await port.apromote("t", "shop", second.fingerprint) is True

    asyncio.run(_async_round_trip())
