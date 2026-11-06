"""C00 credential tests: intake verifies first, encrypts always, logs never."""

from __future__ import annotations

import asyncio

import httpx
from pydantic import SecretStr

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.foundation.secrets.core.crypto import SealedBoxError, new_key, seal, unseal
from inquest.foundation.secrets.core.db_store import DbSecretStore
from inquest.foundation.secrets.core.refs import SecretRef
from inquest.operator.credentials import receive_token, verify_stored
from inquest.operator.github import GitHubClient
from inquest.operator.persistence.stores import DbCredentialStore, build_db_secret_store


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.METADATA).begin() as conn:
        await conn.run_sync(MetadataBase.metadata.create_all)


def _github_client() -> GitHubClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user":
            return httpx.Response(
                200,
                json={"login": "octocat"},
                headers={"x-oauth-scopes": "repo"},
            )
        if request.url.path == "/rate_limit":
            return httpx.Response(200, json={"resources": {"core": {"remaining": 10}}})
        return httpx.Response(200, json=[])

    return GitHubClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_envelope_round_trips_and_refuses_empty() -> None:
    """Seal/unseal invert; empty plaintext and wrong keys fail closed."""
    import pytest

    key = new_key()
    assert unseal(seal(b"token-value", key), key) == b"token-value"
    with pytest.raises(ValueError):
        seal(b"", key)
    with pytest.raises(SealedBoxError):
        unseal(seal(b"token-value", key), new_key())


def test_intake_verifies_then_stores_ciphertext() -> None:
    """Invalid tokens leave no row; stored rows hold bytes, never the value."""

    async def scenario() -> tuple[object, ...]:
        pool = _pool()
        try:
            await _setup(pool)
            stores = DbCredentialStore(pool)
            scopes = await receive_token(
                "acme-shop", "github", SecretStr("good-token"), stores, _github_client()
            )
            assert scopes == ("repo",)

            async def _ciphertext() -> bytes:
                from inquest.operator.persistence.repositories import (
                    CredentialRepository,
                )

                async with pool.session(DatabaseName.METADATA) as session:
                    row = await CredentialRepository(session).get("acme-shop", "github")
                    assert row is not None
                    return bytes(row.ciphertext)

            stored = await _ciphertext()
            assert stored != b"good-token"
            assert b"good-token" not in stored
            assert await verify_stored("acme-shop", "github", stores, _github_client())
            assert await verify_stored("acme-shop", "missing", stores, _github_client()) is False
            assert await stores.revoke("acme-shop", "github") is True
            assert await stores.revoke("acme-shop", "github") is False
            assert await stores.list_for_tenant("acme-shop") == []
            return (stored,)
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_rejected_token_stores_nothing() -> None:
    """401 at intake means no credential row exists afterwards."""

    async def scenario() -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"message": "Bad credentials"})

        pool = _pool()
        try:
            await _setup(pool)
            from inquest.operator.github import GitHubError

            stores = DbCredentialStore(pool)
            client = GitHubClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
            try:
                await receive_token("acme-shop", "github", SecretStr("x"), stores, client)
            except GitHubError:
                pass
            else:
                raise AssertionError("expected GitHubError")
            assert await stores.list_for_tenant("acme-shop") == []
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def test_db_secret_store_serves_chain_shape() -> None:
    """Foundation DbSecretStore resolves tenant refs over operator rows."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            stores = DbCredentialStore(pool)
            await receive_token(
                "acme-shop", "github", SecretStr("chain-token"), stores, _github_client()
            )
            chain = build_db_secret_store(pool)
            assert isinstance(chain, DbSecretStore)
            found = chain.fetch(SecretRef(key="github", tenant_id="acme-shop"))
            assert found is not None and found.get_secret_value() == "chain-token"
            assert chain.fetch(SecretRef(key="github", tenant_id="acme-other")) is None
            assert chain.fetch(SecretRef(key="missing", tenant_id="acme-shop")) is None
            assert chain.fetch(SecretRef(key="github")) is None
        finally:
            await pool.dispose()

    asyncio.run(scenario())
