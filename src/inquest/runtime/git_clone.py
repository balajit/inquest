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
    """Persistent checkout root. Outside the repo; env-configured for prod."""
    configured = os.environ.get("INQUEST_CLONE_BASE", "").strip()
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / "inquest-checkouts"


_SAFE_SEGMENT = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
"""Filesystem-safe scope segments. Mirrors the edge anchor vocabulary."""


def _safe_scope(value: str) -> bool:
    """True when a path scope segment is safe to join under the git home."""
    return bool(value) and ".." not in value and set(value) <= _SAFE_SEGMENT


def checkout_dir(operator_id: str, tenant_id: str, canonical: str) -> Path | None:
    """Persistent checkout path. None when any scope segment is unsafe."""
    if not _safe_scope(operator_id) or not _safe_scope(tenant_id):
        return None
    segments = canonical.split("/")
    if (
        not segments
        or len(segments) > 2
        or not all(part and ".." not in part and set(part) <= _SAFE_SEGMENT for part in segments)
    ):
        return None
    return clone_base().joinpath(operator_id, tenant_id, *segments)


def _sanitize_branch_slug(branch: str) -> str:
    """Filesystem-safe branch slug plus a disambiguator when lossy."""
    import hashlib

    raw = branch.strip()
    if not raw:
        return "branch"
    cleaned = "".join(char if char.isalnum() or char in "._-" else "_" for char in raw).strip("._-")
    if not cleaned:
        cleaned = "branch"
    if cleaned != raw:
        digest = hashlib.sha1(branch.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned}-{digest}"
    return cleaned


def branch_checkout_dir(
    operator_id: str, tenant_id: str, canonical: str, branch: str
) -> Path | None:
    """Sibling checkout for a branch override. Never the canonical dir."""
    dest = checkout_dir(operator_id, tenant_id, canonical)
    if dest is None or not branch.strip():
        return None
    return dest.parent / f"{dest.name}@{_sanitize_branch_slug(branch)}"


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


def _reclaim_partial(dest: Path) -> None:
    """Remove a half-written checkout dir. Best-effort, never raises."""
    import shutil

    try:
        if dest.is_dir() and not (dest / ".git").is_dir():
            shutil.rmtree(dest, ignore_errors=True)
            logger.warning("clone partial reclaimed dest-set=%s", bool(dest))
        elif dest.is_file():
            dest.unlink(missing_ok=True)
    except OSError:
        logger.warning("clone reclaim failed dest-set=%s", bool(dest), exc_info=True)


def _normalize_origin(url: str) -> str:
    """Scheme/case-insensitive origin key. github.com paths fold to lowercase.

    Provider identity for GitHub is case-insensitive (org and repo names are
    not case-distinct), so `Org/Repo` and `org/repo` must compare equal even
    though the stored origin was lowercased at first clone. Other hosts keep
    path case since case-sensitivity there is unconfirmed.
    """
    text = url.strip()
    for scheme in ("https://", "http://", "git://", "ssh://"):
        if text.lower().startswith(scheme):
            text = text[len(scheme) :]
            break
    if "@" in text.split("/", 1)[0]:
        text = text.split("@", 1)[1]
    text = text.rstrip("/")
    if text.endswith(".git"):
        text = text[: -len(".git")]
    host, _, path = text.partition("/")
    host = host.lower()
    if host == "github.com":
        path = path.lower()
    return f"{host}/{path}"


def _origin_matches(dest: Path, remote_url: str) -> bool:
    """True when the existing checkout already tracks this remote.

    Compares the exact stored origin first, then a normalized form so a
    display-case variant of the same GitHub remote (`Org/Repo` vs the
    lowercased origin recorded at first clone) still resolves to a refresh
    instead of a spurious "destination is not an empty checkout" failure.
    """
    result = _run_git(["-C", str(dest), "config", "--get", "remote.origin.url"], 15.0)
    if result.returncode != 0:
        return False
    stored = result.stdout.strip()
    if stored == remote_url:
        return True
    return _normalize_origin(stored) == _normalize_origin(remote_url)


def _scrub_persisted_auth(dest: Path) -> None:
    """Remove any auth header `-c` flags wrote into the checkout's local config.

    `git clone -c http.extraHeader=...` persists that setting into the new
    repo's `.git/config` despite the per-call intent (see `_auth_config`),
    so every later `fetch -c http.extraHeader=...` on that checkout sends
    the header twice and GitHub rejects it with a 400. Best-effort and
    idempotent: a checkout with no persisted header is left untouched.
    """
    _run_git(["-C", str(dest), "config", "--local", "--unset-all", "http.extraHeader"], 15.0)


def _remote_head_sha(
    dest: Path, branch: str | None, token: SecretStr | None, timeout_s: float
) -> str | None:
    """Remote HEAD sha via `ls-remote`. None when it cannot be determined."""
    ref = f"refs/heads/{branch}" if branch else "HEAD"
    args = ["-C", str(dest), *_auth_config(token), "ls-remote", "origin", ref]
    result = _run_git(args, min(timeout_s, 15.0))
    if result.returncode != 0:
        return None
    fields = result.stdout.strip().splitlines()[0].split() if result.stdout.strip() else []
    return fields[0] if fields else None


def _local_head_sha(dest: Path, timeout_s: float) -> str | None:
    """Local HEAD sha. None when it cannot be read; never raises."""
    try:
        return _revision(dest, min(timeout_s, 15.0))
    except CloneError:
        return None


def _checkout_broken(dest: Path) -> bool:
    """True when git metadata lost its refs. A refresh cannot heal this."""
    result = _run_git(["-C", str(dest), "rev-parse", "--verify", "HEAD"], 15.0)
    return result.returncode != 0


def _reclaim_tree(dest: Path) -> None:
    """Remove a broken checkout wholesale. Best-effort, never raises."""
    import shutil

    try:
        shutil.rmtree(dest, ignore_errors=True)
        logger.warning("clone broken checkout reclaimed dest-set=%s", bool(dest))
    except OSError:
        logger.warning("clone reclaim failed dest-set=%s", bool(dest), exc_info=True)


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


def _auth_config(token: SecretStr | None) -> list[str]:
    """Auth as -c flags. Helpers stay disabled so the header is the single source.

    `git clone -c` copies its settings into the new repo's local config, so
    only per-call headers go here — never anything worth persisting. An
    empty credential.helper also silences OS keychains that would otherwise
    inject a second Authorization alongside ours.
    """
    args = ["-c", "credential.helper="]
    if token is not None:
        args += ["-c", f"http.extraHeader={_auth_header(token)}"]
    return args


def _clone_args(
    remote_url: str, dest: Path, branch: str | None, token: SecretStr | None
) -> list[str]:
    """Shallow blobless clone. Auth rides an extra header, never the URL."""
    args = ["-c", "protocol.version=2", "clone", "--depth", str(_DEFAULT_DEPTH)]
    args += ["--single-branch"]
    if branch:
        args += ["--branch", branch]
    args += _auth_config(token)
    args += [remote_url, str(dest)]
    return args


def _fetch_args(dest: Path, token: SecretStr | None) -> list[str]:
    """Fetch with the same single-source auth as clones."""
    return [
        "-C",
        str(dest),
        *_auth_config(token),
        "fetch",
        "origin",
        "--depth",
        str(_DEFAULT_DEPTH),
    ]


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
        """Clone fresh, or fetch-reset an existing checkout of the same remote.

        Fresh clones build in a sibling tmp dir then atomically rename, so a
        restart or network blip never leaves a half-written checkout behind.
        A stale partial dir without .git is reclaimed before retrying.
        """
        if not remote_url.strip():
            raise CloneFailed("remote URL is blank")
        if dest.exists() and (dest / ".git").is_dir() and _origin_matches(dest, remote_url):
            _scrub_persisted_auth(dest)
            if _checkout_broken(dest):
                logger.warning("repo checkout broken, recloning dest-set=%s", bool(dest))
                _reclaim_tree(dest)
            else:
                skip = self._skip_if_unchanged(dest, branch, token, timeout_s)
                if skip is not None:
                    return skip
                return self._refresh(dest, branch, token, timeout_s)
        if dest.exists() and not (dest / ".git").is_dir():
            _reclaim_partial(dest)
        if dest.exists():
            raise CloneFailed(f"destination is not an empty checkout: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp_dest = dest.parent / f"{dest.name}.clone-{os.getpid()}.tmp"
        if tmp_dest.exists():
            _reclaim_partial(tmp_dest)
        result = _run_git(_clone_args(remote_url, tmp_dest, branch, token), timeout_s)
        if result.returncode != 0:
            _reclaim_partial(tmp_dest)
            _check_failed(result, "clone")
        try:
            os.rename(tmp_dest, dest)
        except OSError as exc:
            _reclaim_partial(tmp_dest)
            raise CloneFailed(f"clone publish failed: {dest.name}") from exc
        _scrub_persisted_auth(dest)
        resolved = branch or _default_branch(dest, timeout_s)
        sha = _revision(dest, timeout_s)
        logger.info("repo cloned dest-set=%s branch=%s", bool(dest), resolved)
        return CloneResult(dest=dest, revision_sha=sha, branch=resolved)

    def _skip_if_unchanged(
        self, dest: Path, branch: str | None, token: SecretStr | None, timeout_s: float
    ) -> CloneResult | None:
        """Reuse the checkout as-is when remote and local HEAD already match.

        Best-effort and fails open: any unreadable sha falls through to the
        normal fetch-reset refresh, which stays correct either way.
        """
        remote_sha = _remote_head_sha(dest, branch, token, timeout_s)
        local_sha = _local_head_sha(dest, timeout_s)
        if remote_sha is None or local_sha is None or remote_sha != local_sha:
            return None
        resolved = branch or _default_branch(dest, timeout_s)
        logger.info("repo checkout reused dest-set=%s branch=%s", bool(dest), resolved)
        return CloneResult(dest=dest, revision_sha=local_sha, branch=resolved)

    def _refresh(
        self, dest: Path, branch: str | None, token: SecretStr | None, timeout_s: float
    ) -> CloneResult:
        """Fetch and hard-reset an existing checkout to the remote head."""
        result = _run_git(_fetch_args(dest, token), timeout_s)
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
    "branch_checkout_dir",
    "checkout_dir",
    "clone_base",
    "read_revision",
    "CloneError",
    "CloneFailed",
    "ClonePort",
    "CloneResult",
    "CloneTimeout",
    "GitCliCloner",
]
