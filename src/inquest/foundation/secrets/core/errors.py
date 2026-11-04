"""Fail-closed errors. Names only, never values."""

from __future__ import annotations


class SecretNotFound(LookupError):
    """The secret is absent from every configured store."""

    def __init__(self, key: str) -> None:
        super().__init__(f"secret not found: {key}")
        self.key = key


class SecretNotConfigured(RuntimeError):
    """No usable store for the requested chain. A boot or wiring bug."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"secret store not configured: {detail}")
        self.detail = detail
