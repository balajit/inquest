"""Checkout reading. Bounded corpus assembly from an operator-pinned root.

Reads code and DDL files into the per-port document shapes C05 consumes.
Skips oversized, unreadable, and non-matching files with a TRACE summary —
never per-file log lines. Binary detection is cheap: NUL byte in the head.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.db_mapping import CodeMappingDocument
from inquest.code_intel.facts import CodeFactsDocument
from inquest.code_intel.resources import CodeConfigDocument
from inquest.code_intel.search import CodeSearchDocument
from inquest.code_intel.tables import CodeDdlDocument
from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

DEFAULT_MAX_FILES = 200
DEFAULT_MAX_BYTES = 524288
DEFAULT_CODE_SUFFIXES = (".py", ".java")
DEFAULT_DDL_SUFFIXES = (".sql",)
DEFAULT_CONFIG_SUFFIXES = (".properties", ".yaml", ".yml")
DEFAULT_MAPPING_SUFFIXES = (".xml",)
_PEEK_BYTES = 8192


class CheckoutCorpus(BaseModel):
    """One bounded checkout snapshot. Owned by the checkout reader, never shared."""

    model_config = ConfigDict(frozen=True)

    documents: tuple[CodeSearchDocument, ...] = Field(default=())
    facts_docs: tuple[CodeFactsDocument, ...] = Field(default=())
    ddl_docs: tuple[CodeDdlDocument, ...] = Field(default=())
    configs: tuple[CodeConfigDocument, ...] = Field(default=())
    mapping_docs: tuple[CodeMappingDocument, ...] = Field(default=())
    skipped: tuple[str, ...] = Field(default=(), description="Relative paths skipped and why-not.")


def _is_text(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return b"\x00" not in handle.read(_PEEK_BYTES)
    except OSError:
        return False


@traced("runtime.checkout.read")
@timed("runtime.checkout.read")
def _profile_for(filename: str) -> str:
    """Profile suffix from application-<profile> names, else empty."""
    stem = filename.rsplit(".", 1)[0]
    if "-" in stem:
        return stem.split("-", 1)[1]
    return ""


@traced("runtime.checkout.read")
@timed("runtime.checkout.read")
def read_checkout(
    root: Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    code_suffixes: tuple[str, ...] = DEFAULT_CODE_SUFFIXES,
    ddl_suffixes: tuple[str, ...] = DEFAULT_DDL_SUFFIXES,
    config_suffixes: tuple[str, ...] = DEFAULT_CONFIG_SUFFIXES,
    mapping_suffixes: tuple[str, ...] = DEFAULT_MAPPING_SUFFIXES,
) -> CheckoutCorpus:
    """Sweep a checkout into per-port documents. Sorted for determinism, capped, quiet."""
    documents: list[CodeSearchDocument] = []
    facts_docs: list[CodeFactsDocument] = []
    ddl_docs: list[CodeDdlDocument] = []
    configs: list[CodeConfigDocument] = []
    mapping_docs: list[CodeMappingDocument] = []
    skipped: list[str] = []
    if not root.is_dir():
        raise NotADirectoryError(f"checkout root is not a directory: {root}")
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = str(path.relative_to(root))
        suffix = path.suffix.lower()
        if suffix in code_suffixes:
            kind = "code"
        elif suffix in ddl_suffixes:
            kind = "ddl"
        elif suffix in config_suffixes:
            kind = "config"
        elif suffix in mapping_suffixes:
            kind = "mapping"
        else:
            continue
        if len(documents) + len(ddl_docs) + len(configs) + len(mapping_docs) >= max_files:
            skipped.append(rel)
            continue
        try:
            if path.stat().st_size > max_bytes or not _is_text(path):
                skipped.append(rel)
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            skipped.append(rel)
            continue
        if kind == "ddl":
            ddl_docs.append(CodeDdlDocument(path=rel, text=text))
        elif kind == "config":
            configs.append(CodeConfigDocument(path=rel, text=text, profile=_profile_for(path.name)))
        elif kind == "mapping":
            mapping_docs.append(CodeMappingDocument(path=rel, text=text))
        else:
            documents.append(CodeSearchDocument(path=rel, text=text))
            facts_docs.append(CodeFactsDocument(path=rel, text=text))
    logger.debug(
        "checkout read root=%s docs=%d ddl=%d configs=%d mapping=%d skipped=%d",
        root.name,
        len(documents),
        len(ddl_docs),
        len(configs),
        len(mapping_docs),
        len(skipped),
    )
    if skipped:
        logger.trace("checkout skipped files=%s", bounded(skipped))
    return CheckoutCorpus(
        documents=tuple(documents),
        facts_docs=tuple(facts_docs),
        ddl_docs=tuple(ddl_docs),
        configs=tuple(configs),
        mapping_docs=tuple(mapping_docs),
        skipped=tuple(skipped),
    )


__all__ = [
    "CheckoutCorpus",
    "DEFAULT_CODE_SUFFIXES",
    "DEFAULT_CONFIG_SUFFIXES",
    "DEFAULT_DDL_SUFFIXES",
    "DEFAULT_MAPPING_SUFFIXES",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MAX_FILES",
    "read_checkout",
]
