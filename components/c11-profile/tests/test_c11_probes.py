"""Probe unit tests: definitions, bounded budgets, and pure evaluation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from inquest.profiles import (
    ProbeDefinition,
    ProbePort,
    ProbeResult,
    ProbeStatus,
    is_fresh,
    summarize,
)
from tests.doubles import ScriptedProbePort


def _at(year: int, month: int = 6, day: int = 1) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


def _definition(**overrides: object) -> ProbeDefinition:
    fields: dict[str, object] = {
        "name": "shop-db",
        "datasource_id": "shop",
        "system": "catalog",
    }
    fields.update(overrides)
    return ProbeDefinition(**fields)  # type: ignore[arg-type]


def _result(status: ProbeStatus, observed: datetime | None = None) -> ProbeResult:
    return ProbeResult(
        probe="shop-db",
        status=status,
        observed_at=observed or _at(2026),
    )


def test_definition_requires_identity_and_budget() -> None:
    """Names and systems are mandatory; timeouts stay positive."""
    with pytest.raises(ValidationError):
        ProbeDefinition(datasource_id="shop", system="catalog")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        _definition(timeout_ms=0)
    assert _definition().timeout_ms == 5000


def test_naive_observation_rejected() -> None:
    """Results without timezone info fail fast."""
    with pytest.raises(ValidationError):
        ProbeResult(probe="shop-db", status=ProbeStatus.PASS, observed_at=datetime(2026, 1, 1))


def test_summarize_counts_and_health() -> None:
    """Counts split by status; healthy needs non-empty all-pass."""
    assert summarize([]).healthy is False
    summary = summarize([_result(ProbeStatus.PASS), _result(ProbeStatus.PASS)])
    assert (summary.total, summary.passed, summary.healthy) == (2, 2, True)
    mixed = summarize([_result(ProbeStatus.PASS), _result(ProbeStatus.FAIL)])
    assert mixed.healthy is False
    assert (mixed.passed, mixed.failed) == (1, 1)
    assert summarize([_result(ProbeStatus.TIMEOUT)]).timed_out == 1
    assert summarize([_result(ProbeStatus.UNKNOWN)]).unknown == 1


def test_freshness_window() -> None:
    """Observations count inside their age; the future never does."""
    now = _at(2026, 6, 2)
    assert is_fresh(_result(ProbeStatus.PASS, _at(2026, 6, 1)), now, timedelta(days=2)) is True
    assert is_fresh(_result(ProbeStatus.PASS, _at(2026, 6, 1)), now, timedelta(hours=1)) is False
    assert is_fresh(_result(ProbeStatus.PASS, _at(2026, 6, 3)), now, timedelta(days=2)) is False


def test_scripted_fake_answers_and_records() -> None:
    """Consumer tests script outcomes; unscripted probes stay UNKNOWN."""
    fake = ScriptedProbePort({"shop-db": ProbeStatus.PASS})
    assert isinstance(fake, ProbePort)
    assert fake.run(_definition()).status is ProbeStatus.PASS
    assert fake.run(_definition(name="other-db")).status is ProbeStatus.UNKNOWN
    assert [d.name for d in fake.ran] == ["shop-db", "other-db"]
