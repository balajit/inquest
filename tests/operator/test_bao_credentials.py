"""Unit tests for the Bao-backed credential store. PG faked, Bao faked."""

from __future__ import annotations

import logging as _stdlib_logging

import pytest

from inquest.operator.bao_credentials import BaoCredentialStore, bao_kv_path
from inquest.operator.credentials import CredentialStorePort, CredentialSummary

_DSN = "postgresql+asyncpg://billing_ro:s3cret@db.internal:5432/billing"


class _StubInner:
    """Protocol-shaped PG stand-in. Stores pointer bytes, never secrets."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[str, bytes, tuple[str, ...]]] = {}

    async def put(
        self,
        tenant_id: str,
        name: str,
        provider: str,
        plaintext: bytes,
        scopes: tuple[str, ...],
    ) -> None:
        self.rows[(tenant_id, name)] = (provider, plaintext, scopes)

    async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
        stored = self.rows.get((tenant_id, name))
        return stored[1] if stored is not None else None

    async def provider_of(self, tenant_id: str, name: str) -> str | None:
        stored = self.rows.get((tenant_id, name))
        return stored[0] if stored is not None else None

    async def revoke(self, tenant_id: str, name: str) -> bool:
        return self.rows.pop((tenant_id, name), None) is not None

    async def list_summaries(self, tenant_id: str) -> list[CredentialSummary]:
        return sorted(
            (
                CredentialSummary(name=name, provider=provider, scopes=scopes)
                for (tid, name), (provider, _, scopes) in self.rows.items()
                if tid == tenant_id
            ),
            key=lambda item: item.name,
        )


class _FakeBao:
    """Dict-backed KV. Mirrors client semantics: 404 reads None, deletes idempotent."""

    def __init__(self) -> None:
        self.secrets: dict[str, dict[str, str]] = {}
        self.fail_next_delete = False

    async def put_secret(self, path: str, data: dict[str, str]) -> None:
        self.secrets[path] = dict(data)

    async def get_secret(self, path: str) -> dict[str, str] | None:
        found = self.secrets.get(path)
        return dict(found) if found is not None else None

    async def delete_secret(self, path: str) -> None:
        if self.fail_next_delete:
            self.fail_next_delete = False
            from inquest.foundation.secrets.bao import BaoUnavailable

            raise BaoUnavailable("bao down")
        self.secrets.pop(path, None)


def _store() -> tuple[BaoCredentialStore, _StubInner, _FakeBao]:
    inner = _StubInner()
    bao = _FakeBao()
    return BaoCredentialStore(inner, bao), inner, bao  # type: ignore[arg-type]


def test_conforms_to_credential_port() -> None:
    """The router satisfies the seam it plugs into."""
    store, _, _ = _store()
    assert isinstance(store, CredentialStorePort)


def test_kv_path_is_deterministic_and_quoted() -> None:
    """Stable pointers make puts idempotent and reads stable."""
    assert bao_kv_path("t", "billing") == "tenant/t/datasource/billing"
    assert bao_kv_path("t", "my db") == "tenant/t/datasource/my%20db"


@pytest.mark.asyncio
async def test_put_db_writes_bao_and_pointer_only() -> None:
    """DSN lands in Bao; PG holds the path, never the secret."""
    store, inner, bao = _store()
    await store.put("t", "billing", "db", _DSN.encode(), ("billing",))
    assert bao.secrets["tenant/t/datasource/billing"] == {"dsn": _DSN}
    provider, stored, _ = inner.rows[("t", "billing")]
    assert provider == "db"
    assert stored == b"tenant/t/datasource/billing"
    assert _DSN.encode() != stored


@pytest.mark.asyncio
async def test_put_github_delegates_untouched() -> None:
    """Non-db providers never reach Bao."""
    store, inner, bao = _store()
    await store.put("t", "github", "github", b"gho_x", ())
    assert bao.secrets == {}
    assert inner.rows[("t", "github")][1] == b"gho_x"


@pytest.mark.asyncio
async def test_put_db_refuses_empty_and_non_text() -> None:
    """Fail closed before any Bao I/O on bad material."""
    store, inner, bao = _store()
    with pytest.raises(ValueError):
        await store.put("t", "billing", "db", b"", ())
    with pytest.raises(ValueError):
        await store.put("t", "billing", "db", b"\xff\xfe", ())
    assert bao.secrets == {}
    assert inner.rows == {}


@pytest.mark.asyncio
async def test_fetch_db_resolves_pointer() -> None:
    """Pointer in, DSN out; unknown names miss."""
    store, _, _ = _store()
    await store.put("t", "billing", "db", _DSN.encode(), ())
    assert await store.fetch_plaintext("t", "billing") == _DSN.encode()
    assert await store.fetch_plaintext("t", "missing") is None


@pytest.mark.asyncio
async def test_fetch_github_delegates() -> None:
    """GitHub reads never consult Bao."""
    store, _, bao = _store()
    await store.put("t", "github", "github", b"gho_x", ())
    assert await store.fetch_plaintext("t", "github") == b"gho_x"
    assert bao.secrets == {}


@pytest.mark.asyncio
async def test_fetch_db_absent_or_malformed_bao_is_none() -> None:
    """Missing secrets and wrong shapes fail closed to absence, never raise."""
    store, inner, bao = _store()
    await store.put("t", "billing", "db", _DSN.encode(), ())
    del bao.secrets["tenant/t/datasource/billing"]
    assert await store.fetch_plaintext("t", "billing") is None
    bao.secrets["tenant/t/datasource/billing"] = {"wrong": "shape"}
    assert await store.fetch_plaintext("t", "billing") is None
    inner.rows[("t", "tampered")] = ("db", b"\xff\xfe", ())
    assert await store.fetch_plaintext("t", "tampered") is None


@pytest.mark.asyncio
async def test_revoke_db_destroys_both_copies() -> None:
    """Pointer revoked and Bao versions destroyed; unknown revokes False."""
    store, inner, bao = _store()
    await store.put("t", "billing", "db", _DSN.encode(), ())
    assert await store.revoke("t", "billing") is True
    assert ("t", "billing") not in inner.rows
    assert bao.secrets == {}
    assert await store.revoke("t", "billing") is False


@pytest.mark.asyncio
async def test_revoke_db_survives_bao_outage() -> None:
    """Reads stop at the revoked pointer even when Bao destroy fails."""
    store, inner, bao = _store()
    await store.put("t", "billing", "db", _DSN.encode(), ())
    bao.fail_next_delete = True
    assert await store.revoke("t", "billing") is True
    assert await store.fetch_plaintext("t", "billing") is None


@pytest.mark.asyncio
async def test_provider_of_delegates() -> None:
    """Routing reads the stored provider tag."""
    store, _, _ = _store()
    await store.put("t", "billing", "db", _DSN.encode(), ())
    assert await store.provider_of("t", "billing") == "db"
    assert await store.provider_of("t", "missing") is None


def test_bao_boundary_logs_request_and_landmark_without_secrets() -> None:
    """DEBUG entry plus INFO landmark per call; the DSN never appears."""
    import asyncio

    records: list[_stdlib_logging.LogRecord] = []

    class _Handler(_stdlib_logging.Handler):
        def emit(self, record: _stdlib_logging.LogRecord) -> None:
            records.append(record)

    logger = _stdlib_logging.getLogger("inquest.operator.bao_credentials")
    handler = _Handler()
    logger.addHandler(handler)
    logger.setLevel(_stdlib_logging.DEBUG)
    try:
        store, _, _ = _store()
        asyncio.run(store.put("t", "billing", "db", _DSN.encode(), ()))
        asyncio.run(store.fetch_plaintext("t", "billing"))
    finally:
        logger.removeHandler(handler)

    lines = [record.getMessage() for record in records]
    assert any("store requested" in line and "t" in line for line in lines)
    assert any("stored" in line for line in lines)
    assert any("fetch requested" in line for line in lines)
    assert any("fetched" in line for line in lines)
    assert all("s3cret" not in line for line in lines)
