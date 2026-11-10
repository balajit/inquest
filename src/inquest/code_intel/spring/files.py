"""Spring config file discovery. Base plus profile variants, bounded.

A checkout may carry application/bootstrap resources with optional profile
suffixes (application-prod.yml). This module finds them and labels the
profile so the combiner can select by the active set. Reads are bounded;
oversized files are skipped, never truncated mid-parse.
"""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel.resources import CodeConfigDocument
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MAX_CONFIG_BYTES = 131072
"""Per-file read cap. Larger configs are skipped, not truncated."""

_MAX_CONFIG_FILES = 60
"""Files per checkout. Counted, never all of them."""

_BASE_NAMES = ("application", "bootstrap")
_EXTENSIONS = (".properties", ".yml", ".yaml")


def _profile_for(stem: str) -> str:
    """Profile suffix after the first dash: application-prod -> prod."""
    _, separator, profile = stem.partition("-")
    return profile.strip() if separator else ""


@traced("code.spring.files.find")
@timed("code.spring.files.find")
def find_spring_configs(root: Path) -> tuple[CodeConfigDocument, ...]:
    """Collect Spring config documents under root. Repo-relative paths.

    Matches application/bootstrap with properties/yaml extensions, in any
    directory (config/ subtrees included). Profile comes from the filename
    suffix; base files carry an empty profile.
    """
    logger.debug("spring config discovery requested root=%s", root.name)
    found: list[CodeConfigDocument] = []
    try:
        candidates = sorted(root.rglob("*"))
    except OSError:
        logger.debug("spring config walk failed root=%s", root.name, exc_info=True)
        return ()
    for path in candidates:
        if not path.is_file():
            continue
        stem, suffix = path.stem, path.suffix.lower()
        if suffix not in _EXTENSIONS:
            continue
        if stem not in _BASE_NAMES and not any(stem.startswith(f"{base}-") for base in _BASE_NAMES):
            continue
        try:
            if path.stat().st_size > _MAX_CONFIG_BYTES or len(found) >= _MAX_CONFIG_FILES:
                continue
            text = path.read_text(encoding="utf-8", errors="strict")
        except (OSError, ValueError):
            continue
        try:
            relative = str(path.relative_to(root))
        except ValueError:
            continue
        found.append(
            CodeConfigDocument(
                path=relative,
                text=text,
                profile=_profile_for(stem),
            )
        )
    logger.debug("spring configs discovered root=%s files=%d", root.name, len(found))
    return tuple(found)


__all__ = ["find_spring_configs"]
