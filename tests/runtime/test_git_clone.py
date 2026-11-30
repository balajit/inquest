"""Regression coverage for persistent checkout reuse."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from inquest.runtime import git_clone
from inquest.runtime.git_clone import GitCliCloner


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        },
    )


def _seed_remote(root: Path) -> Path:
    remote = root / "remote.git"
    work = root / "work"
    _git("init", "--bare", str(remote), cwd=root)
    work.mkdir()
    _git("init", cwd=work)
    _git("checkout", "-b", "main", cwd=work)
    (work / "README.md").write_text("seed\n")
    _git("add", "README.md", cwd=work)
    _git("commit", "-m", "seed", cwd=work)
    _git("remote", "add", "origin", str(remote), cwd=work)
    _git("push", "origin", "HEAD:main", cwd=work)
    _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=remote)
    return remote


@pytest.mark.parametrize(
    ("stored", "requested", "matches"),
    (
        (
            "https://github.com/acme/Widget.git",
            "https://github.com/Acme/widget/",
            True,
        ),
        ("https://example.com/Acme/Widget.git", "https://example.com/acme/widget", False),
        ("ssh://git@example.com/acme/widget", "ssh://git@example.com/acme/widget", True),
    ),
)
def test_normalized_origin_matching_preserves_non_github_path_case(
    stored: str, requested: str, matches: bool, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _git("init", cwd=checkout)
    result = subprocess.run(
        ["git", "-C", str(checkout), "config", "remote.origin.url", stored],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0

    assert git_clone._origin_matches(checkout, requested) is matches


def test_clone_scrubs_persisted_auth_header(tmp_path: Path) -> None:
    remote = _seed_remote(tmp_path)
    checkout = tmp_path / "checkout"

    GitCliCloner().clone(remote.as_uri(), checkout, "main", None, 30.0)
    _git("config", "--local", "http.extraHeader", "AUTHORIZATION: basic stale", cwd=checkout)
    git_clone._scrub_persisted_auth(checkout)

    result = subprocess.run(
        ["git", "-C", str(checkout), "config", "--local", "--get-all", "http.extraHeader"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert result.stdout == ""


def test_clone_reuses_checkout_when_remote_head_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = _seed_remote(tmp_path)
    checkout = tmp_path / "checkout"
    cloner = GitCliCloner()
    first = cloner.clone(remote.as_uri(), checkout, "main", None, 30.0)

    def fail_refresh(*args: object, **kwargs: object) -> object:
        raise AssertionError("unchanged checkout should not refresh")

    monkeypatch.setattr(cloner, "_refresh", fail_refresh)
    second = cloner.clone(remote.as_uri(), checkout, "main", None, 30.0)

    assert second.dest == checkout
    assert second.revision_sha == first.revision_sha
    assert second.branch == "main"


def test_clone_falls_through_to_refresh_when_remote_head_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = _seed_remote(tmp_path)
    checkout = tmp_path / "checkout"
    cloner = GitCliCloner()
    first = cloner.clone(remote.as_uri(), checkout, "main", None, 30.0)

    work = tmp_path / "work"
    (work / "README.md").write_text("changed\n")
    _git("add", "README.md", cwd=work)
    _git("commit", "-m", "changed", cwd=work)
    _git("push", "origin", "HEAD:main", cwd=work)

    refreshed = cloner.clone(remote.as_uri(), checkout, "main", None, 30.0)

    assert refreshed.revision_sha != first.revision_sha
    assert (checkout / "README.md").read_text() == "changed\n"


def test_clone_falls_through_when_remote_head_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = _seed_remote(tmp_path)
    checkout = tmp_path / "checkout"
    cloner = GitCliCloner()
    cloner.clone(remote.as_uri(), checkout, "main", None, 30.0)

    monkeypatch.setattr(git_clone, "_remote_head_sha", lambda *args: None)
    refreshed = cloner.clone(remote.as_uri(), checkout, "main", None, 30.0)

    assert refreshed.dest == checkout
