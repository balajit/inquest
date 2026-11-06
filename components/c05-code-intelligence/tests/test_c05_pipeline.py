"""Pipeline tests: per-file try/catch records names, fallback reprocesses."""

from __future__ import annotations

import pytest

from inquest.code_intel import pipeline as pipeline_module
from inquest.code_intel.isolated import extract_corpus_isolated
from inquest.code_intel.pipeline import extract_corpus

_GOOD = """package com.example.shop;

import org.springframework.beans.factory.annotation.Value;

public class ShopConfig {
  @Value("${client.def.browseRestClient.endpoint:}")
  private String browseEndpoint;
}
"""


def _boom(path: str, text: str) -> None:  # type: ignore[no-redef]
    raise AssertionError("unreachable")


def test_failure_records_filename_and_fallback_reprocesses(monkeypatch: pytest.MonkeyPatch) -> None:
    """A primary failure records the filename; fallback saves the file."""
    calls = {"n": 0}

    def flaky(path: str, text: str):
        if path == "bad/ShopConfig.java":
            calls["n"] += 1
            raise RuntimeError("synthetic parse fault")
        from inquest.code_intel.java.boundary import extract_java_boundary as real

        return real(path, text)

    monkeypatch.setattr(pipeline_module, "extract_java_boundary", flaky)
    result = extract_corpus([("ok/ShopConfig.java", _GOOD), ("bad/ShopConfig.java", _GOOD)])
    assert calls["n"] == 1
    assert set(result.results) == {"ok/ShopConfig.java", "bad/ShopConfig.java"}
    assert result.failures == ()
    assert result.fallback_used == 1
    saved = result.results["bad/ShopConfig.java"]
    assert [b.key for b in saved.bindings if b.kind == "value"] == [
        "client.def.browseRestClient.endpoint"
    ]
    assert all(b.source == "fallback" for b in saved.bindings)


def test_double_failure_records_filename_and_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    """When fallback also fails, the filename plus both errors are recorded."""

    def always_boom(path: str, text: str):
        raise RuntimeError("primary fault")

    def fallback_boom(path: str, text: str):
        raise RuntimeError("fallback fault")

    monkeypatch.setattr(pipeline_module, "extract_java_boundary", always_boom)
    monkeypatch.setattr(pipeline_module, "extract_java_boundary_fallback", fallback_boom)
    result = extract_corpus([("bad/ShopConfig.java", _GOOD)])
    assert result.results == {}
    (failure,) = result.failures
    assert failure.path == "bad/ShopConfig.java"
    assert failure.stage == "fallback"
    assert "primary fault" in failure.error
    assert "fallback fault" in failure.error


def test_isolated_matches_in_process_extraction() -> None:
    """Crash isolation preserves results: same docs, same edges, no failures."""
    docs = [
        ("ok/ShopConfig.java", _GOOD),
        ("ok/Other.java", _GOOD.replace("ShopConfig", "Other")),
    ]
    assert extract_corpus_isolated(docs, batch_size=1).results.keys() == (
        extract_corpus(docs).results.keys()
    )
    isolated = extract_corpus_isolated(docs, batch_size=2)
    direct = extract_corpus(docs)
    assert isolated.results == direct.results
    assert isolated.failures == ()
    assert isolated.fallback_used == 0


def test_isolated_timeout_becomes_typed_miss() -> None:
    """A hung worker degrades to recorded worker-stage misses, never a stall."""
    docs = [("a/ShopConfig.java", _GOOD), ("b/ShopConfig.java", _GOOD)]
    result = extract_corpus_isolated(
        docs,
        batch_size=2,
        per_file_timeout_seconds=0,
        min_batch_timeout_seconds=0,
    )
    assert result.results == {}
    assert [failure.path for failure in result.failures] == [
        "a/ShopConfig.java",
        "b/ShopConfig.java",
    ]
    assert all(failure.stage == "worker" for failure in result.failures)
    assert all("Timeout" in failure.error for failure in result.failures)


def test_isolated_rejects_empty_batches() -> None:
    """Zero batch size refuses instead of spinning forever."""
    with pytest.raises(ValueError, match="batch_size"):
        extract_corpus_isolated([("a/ShopConfig.java", _GOOD)], batch_size=0)
