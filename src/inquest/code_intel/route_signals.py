"""Route signals. Served endpoints prove a service; libraries have none.

A checkout counts as route-exposed when a Cloud Foundry manifest declares
an HTTP health-check endpoint, or when Java or Python boundary extraction
finds a served path or SOAP action. The walk is bounded and fail-open:
unreadable files and extractor faults read as no signal, never an error.
"""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel.cloud.cf import parse_cf_manifests
from inquest.code_intel.java.boundary import extract_java_boundary
from inquest.code_intel.python.boundary import extract_python_boundary
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MAX_BYTES = 131072
"""Per-file read cap. Larger files are skipped, not truncated."""

_MAX_FILES = 100
"""Source files inspected per checkout. Counted, never all of them."""


def _read_text(path: Path) -> str | None:
    """Bounded UTF-8 read. Oversized or unreadable files are skipped."""
    try:
        if path.stat().st_size > _MAX_BYTES or not path.is_file():
            return None
        return path.read_text(encoding="utf-8", errors="strict")
    except (OSError, ValueError):
        return None


def _has_manifest_signal(root: Path) -> bool:
    """True when a CF app declares an HTTP health-check endpoint."""
    try:
        manifests = parse_cf_manifests(root)
    except Exception:
        logger.debug("route signal manifest read failed root=%s", root.name, exc_info=True)
        return False
    return any(
        application.health_check_endpoint
        for manifest in manifests
        for application in manifest.applications
    )


def _has_code_signal(root: Path) -> bool:
    """True on the first served path or SOAP action in Java/Python sources."""
    try:
        candidates = sorted(root.rglob("*"))
    except OSError:
        logger.debug("route signal walk failed root=%s", root.name, exc_info=True)
        return False
    files = 0
    for path in candidates:
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in (".java", ".py"):
            continue
        if files >= _MAX_FILES:
            break
        text = _read_text(path)
        if text is None:
            continue
        files += 1
        try:
            relative = str(path.relative_to(root))
        except ValueError:
            continue
        try:
            if suffix == ".java":
                result = extract_java_boundary(relative, text)
                servers = result.servers
                if result.soap_actions:
                    return True
            else:
                servers = extract_python_boundary(relative, text).servers
            for server in servers:
                if server.paths or server.nickname_paths or server.hidden_paths:
                    return True
        except Exception:
            logger.debug(
                "route signal extract failed root=%s path=%s", root.name, relative, exc_info=True
            )
            continue
    return False


@traced("code.route_signals.detect")
@timed("code.route_signals.detect")
def has_route_signal(root: Path) -> bool:
    """Whether the checkout serves routes. Manifests first, then sources."""
    logger.debug("route signal requested root=%s", root.name)
    found = _has_manifest_signal(root) or _has_code_signal(root)
    logger.debug("route signal answered root=%s exposed=%s", root.name, found)
    return found


__all__ = ["has_route_signal"]
