"""Database-backed SecretStore. Tenant-scoped rows, envelope-encrypted values.

The store owns no tables: the caller supplies row access, this class owns the
wire contract (tenant scoping plus decryption). Components keep their rows;
the foundation keeps the shape. Never logs values, keys, or refs beyond names.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from pydantic import SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.secrets.core.crypto import SealedBoxError, unseal
from inquest.foundation.secrets.core.refs import SecretRef

logger = get_logger(__name__)


class StoredSecret(NamedTuple):
    """One encrypted row as the caller hands it over. Bytes only."""

    ciphertext: bytes
    key: bytes


class DbSecretStore:
    """SecretStore over caller-supplied row access. Sync; callers bridge async."""

    name = "db"

    def __init__(self, fetch_row: Callable[[str, str], StoredSecret | None]) -> None:
        """Wire row access: fetch_row(tenant_id, name) or None when absent."""
        self._fetch_row = fetch_row

    def fetch(self, ref: SecretRef) -> SecretStr | None:
        """Decrypt one tenant credential or return None on absence or failure."""
        if not ref.tenant_id or not ref.key:
            return None
        row = self._fetch_row(ref.tenant_id, ref.key)
        if row is None:
            return None
        try:
            plaintext = unseal(row.ciphertext, row.key)
        except SealedBoxError:
            logger.warning("db secret open failed tenant-scoped key=%s", ref.key, exc_info=True)
            return None
        try:
            return SecretStr(plaintext.decode("utf-8"))
        except UnicodeDecodeError:
            logger.warning("db secret undecodable tenant-scoped key=%s", ref.key, exc_info=True)
            return None


__all__ = ["DbSecretStore", "StoredSecret"]
