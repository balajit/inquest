"""C06 git recovery: broken checkouts reclone instead of failing refresh."""

from __future__ import annotations

import subprocess
from pathlib import Path

from inquest.runtime.git_clone import _checkout_broken


def _git(dest: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=dest, check=True, capture_output=True)


def test_broken_checkout_detected_before_first_commit(tmp_path: Path) -> None:
    """An init-only repo has no HEAD: refresh cannot heal it."""
    _git(tmp_path, "init")
    assert _checkout_broken(tmp_path) is True


def test_healthy_checkout_after_commit(tmp_path: Path) -> None:
    """One commit makes HEAD verifiable: refresh stays the path."""
    _git(tmp_path, "init")
    (tmp_path / "README.md").write_text("# hi\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(
        tmp_path,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-m",
        "seed",
    )
    assert _checkout_broken(tmp_path) is False
