"""Unit tests for decoration and bootstrap assembly."""

from __future__ import annotations

import asyncio
import traceback

import pytest
from pydantic import SecretStr

from inquest.bootstrap import Assembled, assemble, teardown
from inquest.foundation.decoration import (
    BudgetEntry,
    DecorationConfig,
    LedgerPort,
    budgeted,
    quota_guarded,
    redact_text,
    redacted,
    retry_typed,
    tenant_scoped,
    timed,
    traced,
)
from inquest.foundation.http import reset_pool as reset_http_pool
from inquest.foundation.persistence import reset_pool as reset_engine_pool
from inquest.foundation.persistence.config import PersistenceConfig
from tests.doubles.fake_ledger import FailingLedger, InMemoryLedger


def test_vocabulary_single_import() -> None:
    """All seven decorators import from one place."""
    assert callable(traced) and callable(timed) and callable(tenant_scoped)
    assert callable(retry_typed)
    assert callable(quota_guarded) and callable(redacted) and callable(budgeted)
    assert DecorationConfig().model_config.get("frozen") is True


def test_redact_text_masks_values() -> None:
    """Every secret substring becomes the mask."""
    assert redact_text("failed with hunter2 inside", ["hunter2"]) == "failed with *** inside"
    assert redact_text("clean message", []) == "clean message"


def test_redacted_scrubs_escaping_errors() -> None:
    """Secret values in messages never escape the boundary."""

    @redacted
    def _leaky(secret: SecretStr) -> str:
        raise ValueError(f"backend said no to {secret.get_secret_value()}")

    with pytest.raises(ValueError) as exc_info:
        _leaky(SecretStr("top-secret-1"))
    assert "top-secret-1" not in str(exc_info.value)
    assert "***" in str(exc_info.value)


def test_redacted_passes_through_without_secrets() -> None:
    """No secrets means the original error escapes untouched."""

    @redacted
    def _plain() -> str:
        raise ValueError("plain failure")

    with pytest.raises(ValueError, match="plain failure"):
        _plain()

    @redacted
    def _ok() -> str:
        return "fine"

    assert _ok() == "fine"


def test_redacted_async() -> None:
    """Async callables scrub the same way."""

    @redacted
    async def _leaky(secret: SecretStr) -> str:
        raise RuntimeError(f"down: {secret.get_secret_value()}")

    async def _main() -> None:
        with pytest.raises(RuntimeError) as exc_info:
            await _leaky(SecretStr("s3cr3t"))
        assert "s3cr3t" not in str(exc_info.value)

    asyncio.run(_main())


def test_redacted_scrubs_exception_chain() -> None:
    """Original cause and context never escape; the traceback stays clean."""
    secret = SecretStr("chain-secret-9")

    @redacted
    def _outer(leaked: SecretStr) -> str:
        try:
            raise ValueError(f"inner blew up on {leaked.get_secret_value()}")
        except ValueError as inner:
            raise RuntimeError(f"outer failed for {leaked.get_secret_value()}") from inner

    with pytest.raises(RuntimeError) as exc_info:
        _outer(secret)
    exc = exc_info.value
    assert "chain-secret-9" not in "".join(traceback.format_exception(exc))
    assert exc.__context__ is None
    assert exc.__cause__ is not None
    assert "chain-secret-9" not in str(exc.__cause__)
    assert "***" in str(exc.__cause__)


def test_budgeted_records_ok_with_cost() -> None:
    """Results carrying tokens and rows land in the ledger."""

    class _Result:
        tokens = 120
        rows = 7

    async def _main() -> None:
        ledger = InMemoryLedger()

        @budgeted(ledger, operation="probe.fetch")
        async def _fetch() -> _Result:
            return _Result()

        assert isinstance(await _fetch(), _Result)
        (entry,) = ledger.entries
        assert isinstance(entry, BudgetEntry)
        assert entry.operation == "probe.fetch" and entry.ok is True
        assert (entry.tokens, entry.rows) == (120, 7)
        assert entry.elapsed_s >= 0.0

    asyncio.run(_main())
    assert isinstance(InMemoryLedger(), LedgerPort)


def test_budgeted_records_failure_and_reraises() -> None:
    """Failures record ok=False and still propagate."""

    async def _main() -> None:
        ledger = InMemoryLedger()

        @budgeted(ledger)
        async def _boom() -> str:
            raise ValueError("bad input")

        with pytest.raises(ValueError, match="bad input"):
            await _boom()
        (entry,) = ledger.entries
        assert entry.ok is False and entry.tokens == 0

    asyncio.run(_main())


def test_budgeted_fail_open_on_ledger_error() -> None:
    """A dead ledger never fails the call."""

    async def _main() -> str:
        @budgeted(FailingLedger(), operation="probe.fetch")
        async def _fetch() -> str:
            return "row"

        return await _fetch()

    assert asyncio.run(_main()) == "row"


def test_bootstrap_assemble_and_teardown() -> None:
    """Assemble wires pools; teardown closes them without errors."""

    async def _main() -> None:
        reset_engine_pool()
        reset_http_pool()
        assembled = assemble(
            PersistenceConfig(
                metadata_dsn=SecretStr("sqlite+aiosqlite:///:memory:"),
                investigations_dsn=SecretStr("sqlite+aiosqlite:///:memory:"),
            )
        )
        assert isinstance(assembled, Assembled)
        await teardown(assembled)
        reset_engine_pool()
        reset_http_pool()

    asyncio.run(_main())
