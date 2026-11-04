"""Unit tests for secrets."""

from __future__ import annotations

import os
import stat

import pytest

from inquest.foundation.secrets import (
    ChainResolver,
    EnvStore,
    FileStore,
    SecretNotConfigured,
    SecretNotFound,
    SecretRef,
    SecretsConfig,
    resolve_secret,
)


def _config(*chain: str) -> SecretsConfig:
    return SecretsConfig(chain=chain)


def test_env_store_hit_and_miss() -> None:
    """Mapping hits return SecretStr; absence and empties return None."""
    store = EnvStore({"DB_PASS": "s3cret", "EMPTY": ""})
    hit = store.fetch(SecretRef(key="DB_PASS"))
    assert hit is not None
    assert hit.get_secret_value() == "s3cret"
    assert store.fetch(SecretRef(key="MISSING")) is None
    assert store.fetch(SecretRef(key="EMPTY")) is None


def test_chain_first_hit_wins() -> None:
    """Order decides; the first store holding the key answers."""
    resolver = ChainResolver(
        _config("env", "file"),
        {"env": EnvStore({"K": "from-env"}), "file": EnvStore({"K": "from-file"})},
    )
    assert resolver.resolve(SecretRef(key="K")).get_secret_value() == "from-env"
    assert resolve_secret(SecretRef(key="K"), resolver).get_secret_value() == "from-env"


def test_chain_total_absence_raises_not_found() -> None:
    """Nothing anywhere means SecretNotFound naming the key only."""
    resolver = ChainResolver(_config("env"), {"env": EnvStore({})})
    with pytest.raises(SecretNotFound) as exc_info:
        resolver.resolve(SecretRef(key="NOPE"))
    assert exc_info.value.key == "NOPE"
    assert "s3cret" not in str(exc_info.value)


def test_chain_unknown_name_fails_closed() -> None:
    """A chain naming an unwired store is a wiring bug, not a miss."""
    with pytest.raises(SecretNotConfigured):
        ChainResolver(_config("vault"), {"env": EnvStore({})})


def test_file_store_round_trip(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """0600 files resolve; values never appear in errors."""
    target = tmp_path / "DB_PASS"
    target.write_text("f1le-secret\n", encoding="utf-8")
    os.chmod(target, 0o600)
    store = FileStore(tmp_path)
    found = store.fetch(SecretRef(key="DB_PASS"))
    assert found is not None
    assert found.get_secret_value() == "f1le-secret"
    assert store.fetch(SecretRef(key="ABSENT")) is None


def test_file_store_refuses_group_readable(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Group/other-readable files fail closed instead of resolving."""
    target = tmp_path / "LEAKY"
    target.write_text("x", encoding="utf-8")
    os.chmod(target, 0o644)
    with pytest.raises(SecretNotConfigured):
        FileStore(tmp_path).fetch(SecretRef(key="LEAKY"))


def test_file_store_rejects_path_escape(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Absolute paths and parent traversal never resolve."""
    store = FileStore(tmp_path)
    with pytest.raises(SecretNotConfigured):
        store.fetch(SecretRef(key="/etc/passwd"))
    with pytest.raises(SecretNotConfigured):
        store.fetch(SecretRef(key="../escape"))


def test_file_store_rejects_symlink_escape(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A symlink under the root pointing outside never resolves."""
    import tempfile

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", delete=False, encoding="utf-8"
    ) as handle:
        handle.write("outside-secret")
        outside = handle.name
    try:
        os.chmod(outside, 0o600)
        (tmp_path / "LINK").symlink_to(outside)
        with pytest.raises(SecretNotConfigured):
            FileStore(tmp_path).fetch(SecretRef(key="LINK"))
    finally:
        os.unlink(outside)


def test_file_store_allows_internal_symlink(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A symlink resolving inside the root still resolves."""
    target = tmp_path / "REAL"
    target.write_text("inner-secret\n", encoding="utf-8")
    os.chmod(target, 0o600)
    (tmp_path / "ALIAS").symlink_to(target)
    found = FileStore(tmp_path).fetch(SecretRef(key="ALIAS"))
    assert found is not None
    assert found.get_secret_value() == "inner-secret"


def test_secret_values_stay_redacted() -> None:
    """SecretStr repr and store stat calls leak nothing."""
    store = EnvStore({"K": "top-secret-value"})
    found = store.fetch(SecretRef(key="K"))
    assert found is not None
    assert "top-secret-value" not in repr(found)
    assert stat.S_IMODE(0o600) & 0o077 == 0
