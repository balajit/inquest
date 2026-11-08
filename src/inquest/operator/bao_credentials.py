"""Database credentials over OpenBao KV. PG rows hold pointers, Bao holds DSNs.

Rows with provider "db" never carry secret bytes in PG: put() writes the DSN
to Bao first, then stores only the sealed KV path through the inner store.
Reads resolve the path and fetch from Bao into memory. Every other provider
delegates to the inner store untouched, so GitHub tokens never touch Bao.
"""

from __future__ import annotations

from urllib.parse import quote

from inquest.foundation.logging import get_logger
from inquest.foundation.secrets.bao import BaoError, BaoKvClient
from inquest.foundation.telemetry import timed, traced
from inquest.operator.credentials import CredentialStorePort, CredentialSummary

logger = get_logger(__name__)

_DB_PROVIDER = "db"
_DSN_FIELD = "dsn"


def bao_kv_path(tenant_id: str, name: str) -> str:
    """Deterministic KV path for one credential. Stable pointers, idempotent puts."""
    return f"tenant/{quote(tenant_id, safe='')}/datasource/{quote(name, safe='')}"


class BaoCredentialStore(CredentialStorePort):
    """CredentialStorePort routing db secrets to Bao, everything else inward."""

    def __init__(self, inner: CredentialStorePort, bao: BaoKvClient) -> None:
        self._inner = inner
        self._bao = bao

    @traced("operator.store.credential.bao.put")
    @timed("operator.store.credential.bao.put")
    async def put(
        self,
        tenant_id: str,
        name: str,
        provider: str,
        plaintext: bytes,
        scopes: tuple[str, ...],
    ) -> None:
        """Bao-first write for db secrets; PG pointer second. Delegates otherwise."""
        if provider != _DB_PROVIDER:
            await self._inner.put(tenant_id, name, provider, plaintext, scopes)
            return
        if not plaintext:
            raise ValueError("refusing to store empty credential")
        try:
            dsn = plaintext.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("refusing non-text database secret") from exc
        path = bao_kv_path(tenant_id, name)
        logger.debug("bao credential store requested tenant_id=%s name=%s", tenant_id, name)
        await self._bao.put_secret(path, {_DSN_FIELD: dsn})
        await self._inner.put(tenant_id, name, _DB_PROVIDER, path.encode("utf-8"), scopes)
        logger.info("bao credential stored tenant_id=%s name=%s", tenant_id, name)

    def supports_provider(self, provider: str) -> bool:
        """The router accepts every provider: db rides Bao, the rest ride inward."""
        return True

    @traced("operator.store.credential.bao.fetch")
    @timed("operator.store.credential.bao.fetch")
    async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
        """DSN bytes for db rows via Bao; delegates for every other provider."""
        provider = await self._inner.provider_of(tenant_id, name)
        if provider is None:
            return None
        if provider != _DB_PROVIDER:
            return await self._inner.fetch_plaintext(tenant_id, name)
        logger.debug("bao credential fetch requested tenant_id=%s name=%s", tenant_id, name)
        pointer = await self._inner.fetch_plaintext(tenant_id, name)
        if pointer is None:
            return None
        try:
            path = pointer.decode("utf-8")
        except UnicodeDecodeError:
            logger.warning(
                "bao pointer undecodable tenant_id=%s name=%s",
                tenant_id,
                name,
                exc_info=True,
            )
            return None
        data = await self._bao.get_secret(path)
        if data is None:
            logger.warning("bao secret absent tenant_id=%s name=%s", tenant_id, name)
            return None
        dsn = data.get(_DSN_FIELD)
        if not dsn:
            logger.warning("bao secret missing dsn field tenant_id=%s name=%s", tenant_id, name)
            return None
        logger.info("bao credential fetched tenant_id=%s name=%s", tenant_id, name)
        return dsn.encode("utf-8")

    @traced("operator.store.credential.bao.revoke")
    @timed("operator.store.credential.bao.revoke")
    async def revoke(self, tenant_id: str, name: str) -> bool:
        """Revoke the PG pointer first (reads stop), then best-effort Bao destroy."""
        provider = await self._inner.provider_of(tenant_id, name)
        if provider != _DB_PROVIDER:
            return await self._inner.revoke(tenant_id, name)
        logger.debug("bao credential revoke requested tenant_id=%s name=%s", tenant_id, name)
        revoked = await self._inner.revoke(tenant_id, name)
        try:
            await self._bao.delete_secret(bao_kv_path(tenant_id, name))
        except BaoError:
            logger.warning(
                "bao credential destroy failed tenant_id=%s name=%s",
                tenant_id,
                name,
                exc_info=True,
            )
        logger.info("bao credential revoked tenant_id=%s name=%s", tenant_id, name)
        return revoked

    async def provider_of(self, tenant_id: str, name: str) -> str | None:
        """Provider tag for one active credential. None on absence or revocation."""
        return await self._inner.provider_of(tenant_id, name)

    async def list_summaries(self, tenant_id: str) -> list[CredentialSummary]:
        """Active credential descriptors for one tenant. Values never leave."""
        return await self._inner.list_summaries(tenant_id)


__all__ = ["BaoCredentialStore", "bao_kv_path"]
