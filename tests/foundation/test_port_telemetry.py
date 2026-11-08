"""Port telemetry wiring. Every package boundary opens spans and records time."""

from __future__ import annotations

import asyncio
from typing import Literal

import pytest

from inquest.foundation.telemetry.core import timing


class _RecordingSpan:
    """Test span capturing attributes. Satisfies the used tracer surface."""

    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}
        self.status: object = None
        self.exceptions: list[BaseException] = []

    def set_attributes(self, attrs: dict[str, object]) -> None:
        """Merge attributes."""
        self.attributes.update(attrs)

    def set_status(self, status: object) -> None:
        """Record status."""
        self.status = status

    def record_exception(self, exc: BaseException) -> None:
        """Record exceptions."""
        self.exceptions.append(exc)

    def __enter__(self) -> _RecordingSpan:
        return self

    def __exit__(self, *args: object) -> Literal[False]:
        """Never suppress."""
        return False


class _RecordingTracer:
    """Test tracer returning recording spans."""

    def __init__(self) -> None:
        self.spans: list[_RecordingSpan] = []

    def start_as_current_span(self, name: str) -> _RecordingSpan:
        """Open a recording span."""
        _ = name
        span = _RecordingSpan()
        self.spans.append(span)
        return span


@pytest.fixture
def _recorder(monkeypatch: pytest.MonkeyPatch) -> _RecordingTracer:
    """Route get_tracer to a recording tracer."""
    from opentelemetry import trace as otel_trace

    recorder = _RecordingTracer()
    monkeypatch.setattr(otel_trace, "get_tracer", lambda _name: recorder)
    return recorder


@pytest.fixture
def _metrics(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Capture timed metric names."""
    seen: list[str] = []

    def _fake(name: str, value: float = 0.0, attributes: dict[str, object] | None = None) -> None:
        seen.append(name)

    monkeypatch.setattr(timing, "emit_counter", _fake)
    return seen


def test_code_search_boundary_is_traced_and_timed(
    _recorder: _RecordingTracer, _metrics: list[str]
) -> None:
    """Code search opens a span with presence flags and records elapsed time."""
    from inquest.code_intel.model import RevisionScope
    from inquest.code_intel.search import (
        CodeSearchDocument,
        CodeSearchRequest,
        CodeSearchService,
    )

    service = CodeSearchService()
    request = CodeSearchRequest(
        scope=RevisionScope(repo_ref="shop", revision="rev-1"),
        query="checkout",
        documents=[CodeSearchDocument(path="shop.py", text="def checkout():\n    pass\n")],
    )
    result = service.search(request)
    assert isinstance(result.hits, list)
    assert _recorder.spans, "search must open at least one span"
    leaf = _recorder.spans[-1]
    assert leaf.attributes["outcome"] == "success"
    assert leaf.attributes["tenant.present"] is False
    assert "code.search.elapsed_s" in _metrics


def test_profile_put_boundary_is_traced_and_timed(
    _recorder: _RecordingTracer, _metrics: list[str]
) -> None:
    """Profile writes open spans and record elapsed time."""
    from inquest.profiles.model import ProfileService, TenantProfile

    service = ProfileService()
    stored = service.put(TenantProfile(tenant_id="t", name="checkout", revision="rev-1"))
    assert stored.name == "checkout"
    assert _recorder.spans, "put must open at least one span"
    assert _recorder.spans[-1].attributes["outcome"] == "success"
    assert "profiles.put.elapsed_s" in _metrics


def test_log_search_boundary_is_traced_and_timed(
    _recorder: _RecordingTracer, _metrics: list[str]
) -> None:
    """Log search opens a span and records elapsed time without leaking the query."""
    from inquest.runtime import InMemoryLogSearchService, LogSearchRequest

    service = InMemoryLogSearchService()
    result = asyncio.run(service.search(LogSearchRequest(tenant_id="t", index="app")))
    assert result.total == 0
    assert _recorder.spans, "log search must open at least one span"
    assert _recorder.spans[-1].attributes["outcome"] == "success"
    assert "runtime.logs.search.elapsed_s" in _metrics


def test_db_mapping_proposal_boundary_is_traced_and_timed(
    _recorder: _RecordingTracer, _metrics: list[str]
) -> None:
    """Proposal builds open a span with success outcome and record elapsed time."""
    from inquest.code_intel.db_mapping import build_proposal

    proposal = build_proposal("billing-checkout")
    assert proposal.is_empty()
    assert _recorder.spans, "proposal must open at least one span"
    assert _recorder.spans[-1].attributes["outcome"] == "success"
    assert "code_intel.db_mapping.proposal.elapsed_s" in _metrics


def test_traced_error_still_records_outcome(
    _recorder: _RecordingTracer, _metrics: list[str]
) -> None:
    """Failing boundaries mark the span and still record timing."""
    from inquest.profiles import ProfileService, ProfileStatus, TenantProfile
    from inquest.profiles.model import ProfileTransitionError

    service = ProfileService()
    service.put(TenantProfile(tenant_id="t", name="checkout", revision="rev-1"))
    before = len(_recorder.spans)
    with pytest.raises(ProfileTransitionError, match="illegal profile transition"):
        service.put(
            TenantProfile(
                tenant_id="t",
                name="checkout",
                revision="rev-1",
                status=ProfileStatus.SUSPENDED,
            )
        )
    assert len(_recorder.spans) > before
    assert _recorder.spans[-1].attributes["outcome"] == "error"
    assert "profiles.put.elapsed_s" in _metrics
