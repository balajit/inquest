"""Store adapters. Explicit inputs only; this package never reads os.environ."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from pathlib import Path

from pydantic import SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.secrets.core.errors import SecretNotConfigured
from inquest.foundation.secrets.core.refs import SecretRef

logger = get_logger(__name__)


class EnvStore:
    """Resolve from an explicit mapping snapshot. The caller owns the snapshot."""

    name = "env"

    def __init__(self, snapshot: Mapping[str, str]) -> None:
        self._snapshot = dict(snapshot)

    def fetch(self, ref: SecretRef) -> SecretStr | None:
        """Return the value or None when absent or empty. Never logs."""
        value = self._snapshot.get(ref.key)
        if not value:
            return None
        return SecretStr(value)


class FileStore:
    """Resolve from files under a root directory. Owner-only permissions required."""

    name = "file"

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)

    def fetch(self, ref: SecretRef) -> SecretStr | None:
        """Read ``<root>/<key>``. Symlinks must resolve inside the root.

        Refuses group/other-readable files and symlink escapes fail-closed.
        """
        if not ref.key or ref.key.startswith("/") or ".." in Path(ref.key).parts:
            logger.warning("secret path rejected key=%s reason=unsafe_path", ref.key)
            raise SecretNotConfigured(f"rejected secret path: {ref.key}")
        path = self._root / ref.key
        if not path.is_file():
            return None
        resolved = path.resolve()
        if not _is_within(resolved, self._root.resolve()):
            logger.warning("secret path rejected key=%s reason=symlink_escape", ref.key)
            raise SecretNotConfigured(f"rejected secret path: {ref.key}")
        mode = stat.S_IMODE(os.stat(resolved).st_mode)
        if mode & 0o077 != 0:
            logger.warning("secret file refused key=%s reason=permissions", ref.key)
            raise SecretNotConfigured(f"refusing group/other-accessible secret file: {ref.key}")
        value = resolved.read_text(encoding="utf-8").strip()
        if not value:
            return None
        return SecretStr(value)


def _is_within(candidate: Path, root: Path) -> bool:
    """True when the resolved candidate stays inside the resolved root."""
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True
