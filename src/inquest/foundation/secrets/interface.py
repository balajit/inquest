"""Seam. Store adapters implement this; the resolver consumes it."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import SecretStr

from inquest.foundation.secrets.core.refs import SecretRef


@runtime_checkable
class SecretStore(Protocol):
    """A secret source. Returns None on absence; raises only on misconfiguration."""

    name: str

    def fetch(self, ref: SecretRef) -> SecretStr | None:
        """Return the secret or None when absent. Never logs values."""
        ...
