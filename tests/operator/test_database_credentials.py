"""Unit tests for database credential intake. Probes faked, stores faked."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from inquest.operator.bao_credentials import BaoCredentialStore
from inquest.operator.credentials import (
    CredentialStorePort,
    DatabaseBackendMissingError,
    DatabaseCredentialError,
    receive_database_credential,
)
from inquest.operator.persistence.stores import DbCredentialStore
from tests.doubles.operator_ports import FakeCredentials

_DSN = "postgresql+asyncpg://billing_ro:s3cret@db.internal:5432/billing"


class _PassProbe:
    """Prober double that accepts everything and records attempts."""

    def __init__(self) -> None:
        self.attempts: list[tuple[str, str]] = []

    async def __call__(self, dsn: SecretStr, dialect: str, *, probe: str = "") -> None:
        self.attempts.append((dsn.get_secret_value(), dialect))


class _FailProbe(_PassProbe):
    """Prober double that records the attempt, then refuses with a reason."""

    def __init__(self, reason: str) -> None:
        super().__init__()
        self.reason = reason

    async def __call__(self, dsn: SecretStr, dialect: str, *, probe: str = "") -> None:
        await super().__call__(dsn, dialect)
        raise DatabaseCredentialError(self.reason)


def test_database_intake_probes_then_stores() -> None:
    """PASS probes store provider db with empty scopes and no secret in the row label."""
    stores = FakeCredentials()
    probe = _PassProbe()
    scopes = asyncio.run(
        receive_database_credential("t", "billing", SecretStr(_DSN), "postgresql", stores, probe)
    )
    assert scopes == ()
    assert probe.attempts == [(_DSN, "postgresql")]
    assert stores.rows[("t", "billing")][0] == "db"


def test_database_intake_refusal_stores_nothing() -> None:
    """A refused probe leaves no row behind."""
    stores = FakeCredentials()
    with pytest.raises(DatabaseCredentialError):
        asyncio.run(
            receive_database_credential(
                "t", "billing", SecretStr(_DSN), "postgresql", stores, _FailProbe("refused")
            )
        )
    assert stores.rows == {}


def test_database_intake_failure_keeps_previous_secret() -> None:
    """Rotation is verify-before-overwrite: a failed re-submit keeps the old DSN."""
    stores = FakeCredentials()
    old = "postgresql+asyncpg://billing_ro:old@db.internal:5432/billing"
    stores.rows[("t", "billing")] = ("db", old.encode(), ())
    with pytest.raises(DatabaseCredentialError):
        asyncio.run(
            receive_database_credential(
                "t", "billing", SecretStr(_DSN), "postgresql", stores, _FailProbe("timeout")
            )
        )
    assert stores.rows[("t", "billing")][1] == old.encode()


def test_database_intake_without_backend_never_probes() -> None:
    """No Bao backend means fail closed before any network attempt."""
    stores = FakeCredentials(db_supported=False)
    probe = _PassProbe()
    with pytest.raises(DatabaseBackendMissingError):
        asyncio.run(
            receive_database_credential(
                "t", "billing", SecretStr(_DSN), "postgresql", stores, probe
            )
        )
    assert probe.attempts == []
    assert stores.rows == {}


def test_envelope_store_signals_no_db_support() -> None:
    """The bare envelope fails closed via supports_provider, checked pre-put."""
    store = DbCredentialStore(None)  # type: ignore[arg-type]
    assert store.supports_provider("db") is False
    assert store.supports_provider("github") is True


def test_router_and_fake_accept_db_provider() -> None:
    """The Bao router and the test double both claim db support."""
    router = BaoCredentialStore(FakeCredentials(), None)  # type: ignore[arg-type]
    assert router.supports_provider("db") is True
    assert FakeCredentials().supports_provider("db") is True
    assert FakeCredentials(db_supported=False).supports_provider("db") is False
    assert FakeCredentials(db_supported=False).supports_provider("github") is True
    assert isinstance(FakeCredentials(), CredentialStorePort)
