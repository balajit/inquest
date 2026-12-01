"""CXT-05 regression: repo kind and provides survive to model-visible projections."""

from __future__ import annotations

from inquest.routing import graph_tools
from inquest.routing.model import RepoEntry
from inquest.routing.prompt import render_repo_line


def _service_entry() -> RepoEntry:
    return RepoEntry(
        repo_root="shop/checkout",
        kind="service",
        service_names=("checkout-handler",),
        owns=("orders",),
    )


def _library_entry() -> RepoEntry:
    return RepoEntry(
        repo_root="shop/common-lib",
        kind="library",
        provides=("com.shop:common-lib",),
        owns=(),
    )


def test_repos_list_and_get_render_kind() -> None:
    """CXT-05 #1: service entries render kind=service; library entries kind=library."""
    entries = (_service_entry(), _library_entry())
    listed = graph_tools.repos_list(entries)
    by_root = {row["repo_root"]: row for row in listed["repos"]}
    assert by_root["shop/checkout"]["kind"] == "service"
    assert by_root["shop/common-lib"]["kind"] == "library"

    got = graph_tools.repos_get(entries, "shop/common-lib")
    assert got["kind"] == "library"


def test_repos_get_carries_provides_within_a_bound() -> None:
    """CXT-05 #2: library coordinates appear in repos.get."""
    entries = (_library_entry(),)
    got = graph_tools.repos_get(entries, "shop/common-lib")
    assert got["provides"] == ["com.shop:common-lib"]


def test_long_summary_and_workflows_cannot_truncate_kind_or_provides() -> None:
    """CXT-05 #3: identity fields survive even extreme descriptive-text overruns."""
    entry = RepoEntry(
        repo_root="shop/common-lib",
        kind="library",
        provides=("com.shop:common-lib",),
        summary="s " * 400,
        responsibilities="r " * 400,
        workflows="w " * 400,
    )
    line = render_repo_line(entry)
    assert "kind=library" in line
    assert "provides=com.shop:common-lib" in line


def test_empty_provides_is_proven_empty_not_unavailable() -> None:
    """CXT-05 #4: an empty provides list renders as absent, not an unavailable marker."""
    entry = _service_entry()
    assert entry.provides == ()
    line = render_repo_line(entry)
    assert "provides=" not in line
    got = graph_tools.repos_get((entry,), "shop/checkout")
    assert got["provides"] == []


def test_curated_and_mined_fields_remain_distinguishable() -> None:
    """CXT-05 #5: curated prose and mined identity use distinct, non-overlapping labels."""
    entry = RepoEntry(
        repo_root="shop/common-lib",
        kind="library",
        provides=("com.shop:common-lib",),
        summary="curated one-line description",
        responsibilities="curated: owns shared validation",
    )
    line = render_repo_line(entry)
    assert "kind=" in line and "provides=" in line
    assert "responsibilities=curated:" in line


def test_prompt_budget_unaffected_by_kind_and_provides() -> None:
    """CXT-05 #6: existing per-repo token budget still holds with kind/provides present."""
    from inquest.routing.prompt import estimate_tokens

    entry = RepoEntry(
        repo_root="shop/big",
        kind="library",
        provides=("com.shop:big-lib",),
        service_names=("big-service",),
        owns=tuple(f"table_{index}" for index in range(30)),
        summary="does big things across the estate with many tables",
        responsibilities="owns operational health " * 20,
        workflows="handles checkout flow " * 20,
    )
    assert estimate_tokens(render_repo_line(entry)) <= 100
