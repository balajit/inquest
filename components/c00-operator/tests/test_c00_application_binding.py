"""C00 binding tests: sharp seams over the loose systems dicts."""

from __future__ import annotations

import pytest

from inquest.operator.applications import (
    DatasourceBinding,
    decode_binding,
    encode_binding,
    validate_bindings,
)


def test_binding_round_trips() -> None:
    """Decode then encode is stable; nothing is lost in the dict form."""
    entry = {
        "datasource_id": "billing-db",
        "dialect": "postgresql",
        "credential": "billing-ro",
        "schemas": "billing, ledger",
        "tables": "orders, order_item",
        "verified": "true",
    }
    binding = decode_binding(entry)
    assert binding == DatasourceBinding(
        datasource_id="billing-db",
        dialect="postgresql",
        credential="billing-ro",
        schemas=("billing", "ledger"),
        tables=("order_item", "orders"),
        verified=True,
    )
    assert decode_binding(encode_binding(binding)) == binding


def test_binding_defaults_fill_in() -> None:
    """Missing keys take defaults: postgres dialect, empty scope, unverified."""
    binding = decode_binding({"datasource_id": "billing-db"})
    assert binding.dialect == "postgresql"
    assert binding.schemas == ()
    assert binding.tables == ()
    assert binding.verified is False


def test_binding_rejects_off_shape_entries() -> None:
    """Blank ids, unknown dialects, unknown keys, and bad flags all refuse."""
    with pytest.raises(ValueError, match="datasource_id"):
        decode_binding({"datasource_id": "  "})
    with pytest.raises(ValueError, match="dialect"):
        decode_binding({"datasource_id": "billing-db", "dialect": "sqlite"})
    with pytest.raises(ValueError, match="unknown binding keys"):
        decode_binding({"datasource_id": "billing-db", "dsn": "secret"})
    with pytest.raises(ValueError, match="verified"):
        decode_binding({"datasource_id": "billing-db", "verified": "maybe"})


def test_validate_bindings_names_problems() -> None:
    """Dup ids and verified-without-credential are errors; unverified warns."""
    findings = validate_bindings(
        [
            {"datasource_id": "billing-db", "verified": "true"},
            {"datasource_id": "billing-db"},
            {"datasource_id": "ledger-db"},
            {"datasource_id": "ghost-db", "dialect": "sqlite"},
        ]
    )
    by_code = [finding.code for finding in findings]
    assert by_code.count("binding-duplicate") == 1
    assert by_code.count("binding-invalid") == 2
    assert by_code.count("binding-unverified") == 1
    assert all(
        finding.severity == "error" for finding in findings if finding.code != "binding-unverified"
    )


def test_validate_bindings_empty_is_clean() -> None:
    """No bindings means nothing to check, not a failure."""
    assert validate_bindings([]) == ()
    assert (
        validate_bindings(
            [
                {
                    "datasource_id": "billing-db",
                    "credential": "billing-ro",
                    "schemas": "billing",
                    "tables": "orders",
                    "verified": "true",
                }
            ]
        )
        == ()
    )
