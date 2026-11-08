"""C00 org capture: outcomes, branches, locks, and sweeps over fakes."""

from __future__ import annotations

import time
from pathlib import Path

from inquest.operator.org_capture import (
    bucket_for,
    ephemeral_branch_dir,
    sanitize_branch,
    sweep_ephemeral_checkouts,
)
from inquest.runtime.clone_lock import CloneBusy, hold_clone_lock
from inquest.runtime.git_clone import CloneAuthFailed, CloneFailed, CloneTimeout


def test_bucket_for_maps_typed_failures() -> None:
    """Each clone failure lands in exactly one closed outcome."""
    assert bucket_for(CloneAuthFailed("nope")) == "auth_failed"
    assert bucket_for(CloneTimeout("slow")) == "timeout"
    assert bucket_for(CloneFailed("destination is not an empty checkout: x")) == "failed"
    assert bucket_for(CloneFailed("remote says not found")) == "not_found"
    assert bucket_for(CloneFailed("boom")) == "failed"
    assert bucket_for(ValueError("odd")) == "failed"


def test_sanitize_branch_keeps_clean_slugs() -> None:
    """Plain branch names survive untouched; hostile ones gain a disambiguator."""
    assert sanitize_branch("main") == "main"
    slashed = sanitize_branch("feature/blue-green")
    assert "/" not in slashed
    assert slashed.startswith("feature_blue-green-")
    assert sanitize_branch("") == "branch"


def test_ephemeral_dir_sits_beside_the_canonical_one(tmp_path: Path) -> None:
    """Branch checkouts never share the stored dir."""
    canonical = ephemeral_branch_dir(tmp_path, "t", "acme/shop", "main")
    other = ephemeral_branch_dir(tmp_path, "t", "acme/shop", "blue")
    assert canonical != other
    assert canonical.parent == tmp_path / "t" / "acme"
    assert other.name.startswith("shop@")


def test_sweep_drops_only_expired_branches(tmp_path: Path) -> None:
    """Fresh overrides survive; expired ones are removed and counted."""
    old = tmp_path / "t" / "acme" / "shop@blue-12345678"
    new = tmp_path / "t" / "acme" / "shop@main"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    ancient = time.time() - 8 * 24 * 3600
    import os

    os.utime(old, (ancient, ancient))
    assert sweep_ephemeral_checkouts(tmp_path) == 1
    assert not old.exists()
    assert new.is_dir()
    assert sweep_ephemeral_checkouts(Path("/nonexistent-base")) == 0


def test_clone_lock_second_writer_fails_closed(tmp_path: Path) -> None:
    """One holder per dest; the second writer backs off with a typed error."""
    dest = tmp_path / "shop"
    try:
        with hold_clone_lock(dest):
            try:
                with hold_clone_lock(dest):
                    raise AssertionError("second hold must not succeed")
            except CloneBusy:
                pass
    finally:
        marker = dest.parent / "shop.lock"
        if marker.exists():
            marker.unlink()
    assert not (dest.parent / "shop.lock").exists()


def test_clone_lock_reclaims_stale_markers(tmp_path: Path) -> None:
    """A crashed writer's marker expires instead of blocking the dest forever."""
    import os

    dest = tmp_path / "shop"
    marker = dest.parent / "shop.lock"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("dead")
    ancient = time.time() - 3600
    os.utime(marker, (ancient, ancient))
    with hold_clone_lock(dest, timeout_s=1.0):
        pass
    assert not marker.exists()
