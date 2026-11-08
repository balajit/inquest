"""Credential intake orchestration. Verify first, encrypt second, log neither.

Token intake runs the read-only GitHub probe before anything is stored: an
invalid token fails the intake with no row written. Stored credentials are
bytes in the repository layer only; orchestration sees SecretStr in memory.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pydantic import SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.github import GitHubClient, GitHubError

logger = get_logger(__name__)

_DB_PROVIDER = "db"
"""Provider tag routed to the Bao backend. Never stored in the envelope."""


class DatabaseCredentialError(Exception):
    """Typed database probe failure. Reason is closed: refused, timeout, unavailable."""

    def __init__(self, reason: str = "unavailable") -> None:
        """Carry the closed reason as both message and attribute."""
        super().__init__(reason)
        self.reason = reason


class DatabaseBackendMissingError(Exception):
    """A db credential reached a store with no Bao backend. Fail closed, never store."""


@dataclass(frozen=True)
class CredentialSummary:
    """One stored credential, described. Secret material never included."""

    name: str
    provider: str
    scopes: tuple[str, ...]


@runtime_checkable
class CredentialStorePort(Protocol):
    """Encrypted tenant credentials. Plaintext only via fetch, never listed."""

    async def put(
        self,
        tenant_id: str,
        name: str,
        provider: str,
        plaintext: bytes,
        scopes: tuple[str, ...],
    ) -> None:
        """Encrypt and upsert. Replays rotate in place."""
        ...

    async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
        """Decrypt one credential for in-memory use. None on absence."""
        ...

    async def provider_of(self, tenant_id: str, name: str) -> str | None:
        """Provider tag for one active credential. None on absence or revocation."""
        ...

    async def revoke(self, tenant_id: str, name: str) -> bool:
        """Mark revoked; in-flight uses finish, new uses fail. False when absent."""
        ...

    async def list_summaries(self, tenant_id: str) -> list[CredentialSummary]:
        """Active credential descriptors for one tenant. Values never listed."""
        ...

    def supports_provider(self, provider: str) -> bool:
        """True when put() accepts this provider. Fail-closed routing lives here."""
        ...


class DatabaseProber(Protocol):
    """Live database check. Returns on PASS, raises DatabaseCredentialError otherwise."""

    async def __call__(self, dsn: SecretStr, dialect: str, *, probe: str = ...) -> None:
        """Prove the DSN answers SELECT 1. Secrets stay in arguments, never in errors."""
        ...


@traced("operator.credential.receive")
@timed("operator.credential.receive")
async def receive_token(
    tenant_id: str,
    name: str,
    token: SecretStr,
    stores: CredentialStorePort,
    client: GitHubClient | None = None,
) -> tuple[str, ...]:
    """Verify a GitHub token, then encrypt and store it. Returns observed scopes.

    Verification precedes storage: a rejected token leaves no row behind.
    The token itself never reaches logs, rows, or return values.
    """
    probe = client or GitHubClient()
    try:
        identity = await probe.verify_token(token)
    except GitHubError:
        logger.warning("credential rejected tenant_id=%s name=%s", tenant_id, name, exc_info=True)
        raise
    await stores.put(
        tenant_id, name, "github", token.get_secret_value().encode("utf-8"), identity.scopes
    )
    logger.info("credential accepted tenant_id=%s name=%s", tenant_id, name)
    return identity.scopes


@traced("operator.credential.reverify")
@timed("operator.credential.reverify")
async def verify_stored(
    tenant_id: str,
    name: str,
    stores: CredentialStorePort,
    client: GitHubClient | None = None,
) -> bool:
    """Re-probe a stored credential without re-presenting it. True when valid."""
    plaintext = await stores.fetch_plaintext(tenant_id, name)
    if plaintext is None:
        return False
    probe = client or GitHubClient()
    try:
        await probe.verify_token(SecretStr(plaintext.decode("utf-8")))
    except (GitHubError, UnicodeDecodeError):
        logger.warning(
            "stored credential failed re-probe tenant_id=%s name=%s",
            tenant_id,
            name,
            exc_info=True,
        )
        return False
    logger.debug("stored credential re-verified tenant_id=%s name=%s", tenant_id, name)
    return True


@traced("operator.credential.receive_database")
@timed("operator.credential.receive_database")
async def receive_database_credential(
    tenant_id: str,
    name: str,
    dsn: SecretStr,
    dialect: str,
    stores: CredentialStorePort,
    probe: DatabaseProber,
) -> tuple[str, ...]:
    """Verify a database DSN with SELECT 1, then route it to the Bao backend.

    Verification precedes storage: a refused probe leaves no row behind, and a
    failed re-submit keeps the previous secret (put only runs after PASS).
    Returns empty scopes; databases carry no provider scopes.
    """
    logger.debug(
        "database credential intake requested tenant_id=%s name=%s dialect=%s",
        tenant_id,
        name,
        dialect,
    )
    if not stores.supports_provider(_DB_PROVIDER):
        logger.warning(
            "database credential refused tenant_id=%s name=%s reason=no-backend",
            tenant_id,
            name,
        )
        raise DatabaseBackendMissingError(
            "database credentials need the Bao backend; refusing to store in the envelope"
        )
    try:
        await probe(dsn, dialect)
    except DatabaseCredentialError:
        logger.warning(
            "database credential rejected tenant_id=%s name=%s", tenant_id, name, exc_info=True
        )
        raise
    await stores.put(tenant_id, name, _DB_PROVIDER, dsn.get_secret_value().encode("utf-8"), ())
    logger.info("database credential accepted tenant_id=%s name=%s", tenant_id, name)
    return ()


__all__ = [
    "CredentialStorePort",
    "CredentialSummary",
    "DatabaseBackendMissingError",
    "DatabaseCredentialError",
    "DatabaseProber",
    "receive_database_credential",
    "receive_token",
    "verify_stored",
]
