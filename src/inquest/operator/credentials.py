"""Credential intake orchestration. Verify first, encrypt second, log neither.

Token intake runs the read-only GitHub probe before anything is stored: an
invalid token fails the intake with no row written. Stored credentials are
bytes in the repository layer only; orchestration sees SecretStr in memory.
"""

from __future__ import annotations

from pydantic import SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.github import GitHubClient, GitHubError
from inquest.operator.persistence.stores import DbCredentialStore

logger = get_logger(__name__)


@traced("operator.credential.receive")
@timed("operator.credential.receive")
async def receive_token(
    tenant_id: str,
    name: str,
    token: SecretStr,
    stores: DbCredentialStore,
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
    stores: DbCredentialStore,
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


__all__ = ["receive_token", "verify_stored"]
