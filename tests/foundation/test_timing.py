"""Unit tests for the timed decorator."""

from __future__ import annotations

import asyncio

import pytest

from inquest.foundation.telemetry.core import timing
from inquest.foundation.telemetry.core.timing import timed


def test_timed_sync_preserves_result_and_emits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sync calls keep their result and record one duration counter."""
    seen: list[tuple[str, float, dict[str, object]]] = []

    def _fake(name: str, value: float, attributes: dict[str, object] | None = None) -> None:
        seen.append((name, value, dict(attributes or {})))

    monkeypatch.setattr(timing, "emit_counter", _fake)

    @timed("probe.op")
    def _add(left: int, right: int) -> int:
        return left + right

    assert _add(2, 3) == 5
    assert len(seen) == 1
    name, elapsed, attrs = seen[0]
    assert name == "probe.op.elapsed_s"
    assert elapsed >= 0.0
    assert attrs == {"operation": "probe.op"}


def test_timed_async_preserves_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """Async callables keep their result through the timer."""
    seen: list[str] = []

    def _fake(name: str, value: float = 0.0, attributes: dict[str, object] | None = None) -> None:
        seen.append(name)

    monkeypatch.setattr(timing, "emit_counter", _fake)

    @timed("probe.fetch")
    async def _fetch() -> str:
        return "row"

    assert asyncio.run(_fetch()) == "row"
    assert seen == ["probe.fetch.elapsed_s"]


def test_timed_records_then_reraises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Failures still record timing before propagating."""
    seen: list[str] = []

    def _fake(name: str, value: float = 0.0, attributes: dict[str, object] | None = None) -> None:
        seen.append(name)

    monkeypatch.setattr(timing, "emit_counter", _fake)

    @timed("probe.fail")
    def _boom() -> None:
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError, match="nope"):
        _boom()
    assert seen == ["probe.fail.elapsed_s"]


def test_timed_fail_open_when_metrics_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken metric backend never breaks the wrapped function."""

    def _raise(name: str, value: float = 0.0, attributes: dict[str, object] | None = None) -> None:
        raise RuntimeError("metrics down")

    monkeypatch.setattr(timing, "emit_counter", _raise)

    @timed("probe.degraded")
    def _ping() -> str:
        return "pong"

    assert _ping() == "pong"


def test_timed_default_operation_is_qualname(monkeypatch: pytest.MonkeyPatch) -> None:
    """Omitted operations fall back to the qualified function name."""
    seen: list[str] = []

    def _fake(name: str, value: float = 0.0, attributes: dict[str, object] | None = None) -> None:
        seen.append(name)

    monkeypatch.setattr(timing, "emit_counter", _fake)

    @timed()
    def _work() -> str:
        return "done"

    assert _work() == "done"
    assert seen == ["test_timed_default_operation_is_qualname.<locals>._work.elapsed_s"]
