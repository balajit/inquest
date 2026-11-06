"""Foundation secret store tests: envelope round-trip and tenant scoping."""

from __future__ import annotations

import pytest

from inquest.foundation.secrets import (
    DbSecretStore,
    SealedBoxError,
    StoredSecret,
    new_key,
    seal,
    unseal,
)
from inquest.foundation.secrets.core.refs import SecretRef


def test_envelope_round_trips() -> None:
    """Seal/unseal invert; wrong keys and empties fail closed without values."""
    key = new_key()
    assert unseal(seal(b"token", key), key) == b"token"
    with pytest.raises(ValueError):
        seal(b"", key)
    with pytest.raises(SealedBoxError) as exc:
        unseal(seal(b"token", key), new_key())
    assert "token" not in str(exc.value)


def test_db_store_scopes_and_fails_closed() -> None:
    """Tenant plus key address rows; anything missing or wrong yields None."""
    rows = {("acme", "github"): StoredSecret(ciphertext=b"", key=b"")}
    material = new_key()
    rows[("acme", "github")] = StoredSecret(ciphertext=seal(b"s3cret", material), key=material)
    store = DbSecretStore(lambda tenant_id, name: rows.get((tenant_id, name)))
    found = store.fetch(SecretRef(key="github", tenant_id="acme"))
    assert found is not None and found.get_secret_value() == "s3cret"
    assert store.fetch(SecretRef(key="github", tenant_id="other")) is None
    assert store.fetch(SecretRef(key="missing", tenant_id="acme")) is None
    assert store.fetch(SecretRef(key="github")) is None


def test_db_store_survives_tampered_ciphertext() -> None:
    """Corrupted rows fail closed with a warning, never an exception."""
    key = new_key()
    broken = StoredSecret(ciphertext=b"not-a-token", key=key)
    store = DbSecretStore(lambda tenant_id, name: broken)
    assert store.fetch(SecretRef(key="github", tenant_id="acme")) is None
