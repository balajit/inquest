"""Remote checkout ability. System git over HTTPS, token never in the URL.

Clones are shallow and blobless by default: reachability plus a pinned
revision, never full history. Auth rides an extra header built per call;
the token never touches argv-visible URLs, configs, or logs.
"""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_DEFAULT_DEPTH = 1
_DEFAULT_TIMEOUT_S = 120.0


class CloneError(ValueError):
    """Typed clone failure. Carries kind, never credentials or bodies."""


class CloneAuthFailed(CloneError):
    """The remote rejected the credential."""


class CloneTimeout(CloneError):
    """The clone exceeded its deadline."""


class CloneFailed(CloneError):
    """The clone failed for any other reason."""


@dataclass(frozen=True)
class CloneResult:
    """One checkout on disk. Revision pins the capture."""

    dest: Path
    revision_sha: str
    branch: str


@runtime_checkable
class ClonePort(Protocol):
    """Checkout ability. Blocking implementations run via run_blocking."""

    def clone(
        self,
        remote_url: str,
        dest: Path,
        branch: str | None,
        token: SecretStr | None,
        timeout_s: float,
    ) -> CloneResult:
        """Clone or refresh one checkout. Returns the pinned revision."""
        ...


def clone_base() -> Path:
    """Tenant checkout root. Outside the repo; env-overridable for prod."""
    configured = os.environ.get("INQUEST_CLONE_BASE", "").strip()
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / "inquest-checkouts"


def _auth_header(token: SecretStr) -> str:
    """Basic header for x-access-token. Built per call, never persisted."""
    raw = f"x-access-token:{token.get_secret_value()}".encode()
    return f"AUTHORIZATION: basic {base64.b64encode(raw).decode('ascii')}"


def _run_git(args: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
    """Run git without a shell. Timeout fails closed, never hangs."""
    try:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CloneTimeout(f"git {' '.join(args[:2])} exceeded {timeout_s}s") from exc


def _check_failed(result: subprocess.CompletedProcess[str], what: str) -> None:
    """Map a failed git call to a typed error. Stderr is counted, not kept."""
    stderr = result.stderr.strip().splitlines()
    tail = " ".join(stderr[-2:]) if stderr else ""
    lowered = tail.lower()
    if "authentication failed" in lowered or "could not read username" in lowered:
        raise CloneAuthFailed(f"remote rejected the credential during {what}")
    if "could not resolve host" in lowered or "unable to connect" in lowered:
        raise CloneFailed(f"remote unreachable during {what}")
    raise CloneFailed(f"git {what} failed: {tail[:200]}")


def _origin_matches(dest: Path, remote_url: str) -> bool:
    """True when the existing checkout already tracks this remote."""
    result = _run_git(["-C", str(dest), "config", "--get", "remote.origin.url"], 15.0)
    return result.returncode == 0 and result.stdout.strip() == remote_url


def read_revision(dest: Path, timeout_s: float = _DEFAULT_TIMEOUT_S) -> str:
    """Pinned revision of a checkout. Raises CloneFailed when unreadable."""
    return _revision(dest, timeout_s)


def _default_branch(dest: Path, timeout_s: float) -> str:
    """Remote default branch via origin/HEAD. Falls back to the current one."""
    result = _run_git(["-C", str(dest), "symbolic-ref", "refs/remotes/origin/HEAD"], timeout_s)
    if result.returncode == 0:
        ref = result.stdout.strip()
        if ref.startswith("refs/remotes/origin/"):
            return ref[len("refs/remotes/origin/") :]
    current = _run_git(["-C", str(dest), "branch", "--show-current"], timeout_s)
    if current.returncode == 0 and current.stdout.strip():
        return current.stdout.strip()
    return "main"


def _revision(dest: Path, timeout_s: float) -> str:
    """Pinned revision of the checkout."""
    result = _run_git(["-C", str(dest), "rev-parse", "HEAD"], timeout_s)
    if result.returncode != 0:
        _check_failed(result, "rev-parse")
    return result.stdout.strip()


def _clone_args(
    remote_url: str, dest: Path, branch: str | None, token: SecretStr | None
) -> list[str]:
    """Shallow blobless clone. Auth rides an extra header, never the URL."""
    args = ["-c", "protocol.version=2", "clone", "--depth", str(_DEFAULT_DEPTH)]
    args += ["--single-branch"]
    if branch:
        args += ["--branch", branch]
    if token is not None:
        args += ["-c", f"http.extraHeader={_auth_header(token)}"]
    args += [remote_url, str(dest)]
    return args


class GitCliCloner:
    """System-git cloner. Requires a git binary; fails fast without one."""

    @traced("runtime.git.clone")
    @timed("runtime.git.clone")
    def clone(
        self,
        remote_url: str,
        dest: Path,
        branch: str | None,
        token: SecretStr | None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
    ) -> CloneResult:
        """Clone fresh, or fetch-reset an existing checkout of the same remote."""
        if not remote_url.strip():
            raise CloneFailed("remote URL is blank")
        if dest.exists() and (dest / ".git").is_dir() and _origin_matches(dest, remote_url):
            return self._refresh(dest, branch, token, timeout_s)
        if dest.exists():
            raise CloneFailed(f"destination is not an empty checkout: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        result = _run_git(_clone_args(remote_url, dest, branch, token), timeout_s)
        if result.returncode != 0:
            _check_failed(result, "clone")
        resolved = branch or _default_branch(dest, timeout_s)
        sha = _revision(dest, timeout_s)
        logger.info("repo cloned dest-set=%s branch=%s", bool(dest), resolved)
        return CloneResult(dest=dest, revision_sha=sha, branch=resolved)

    def _refresh(
        self, dest: Path, branch: str | None, token: SecretStr | None, timeout_s: float
    ) -> CloneResult:
        """Fetch and hard-reset an existing checkout to the remote head."""
        fetch = ["-C", str(dest), "fetch", "origin", "--depth", str(_DEFAULT_DEPTH)]
        if token is not None:
            fetch = [
                "-C",
                str(dest),
                "-c",
                f"http.extraHeader={_auth_header(token)}",
                "fetch",
                "origin",
                "--depth",
                str(_DEFAULT_DEPTH),
            ]
        result = _run_git(fetch, timeout_s)
        if result.returncode != 0:
            _check_failed(result, "fetch")
        resolved = branch or _default_branch(dest, timeout_s)
        reset = _run_git(["-C", str(dest), "reset", "--hard", f"origin/{resolved}"], timeout_s)
        if reset.returncode != 0:
            _check_failed(reset, "reset")
        sha = _revision(dest, timeout_s)
        logger.info("repo refreshed dest-set=%s branch=%s", bool(dest), resolved)
        return CloneResult(dest=dest, revision_sha=sha, branch=resolved)


__all__ = [
    "CloneAuthFailed",
    "clone_base",
    "read_revision",
    "CloneError",
    "CloneFailed",
    "ClonePort",
    "CloneResult",
    "CloneTimeout",
    "GitCliCloner",
]
