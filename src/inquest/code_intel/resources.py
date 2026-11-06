"""Config resource reading. Properties plus YAML, flattened, precedence-ordered.

Parsers are pure and bounded: properties use last-wins semantics, YAML uses
safe load with dotted flattening, and values are never executed. Secrets are
redacted by key shape at the boundary where values leave this module.
"""

from __future__ import annotations

import re

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.capabilities import CapabilityDescriptor

_SECRET_KEY_RE = re.compile(
    r"(secret|passwd|password|pwd|token|api[_-]?key|client[_-]?secret"
    r"|private[_-]?key|credential)",
    re.IGNORECASE,
)
_PROP_LINE_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*[:=]\s*(.*?)\s*$")
_PLACEHOLDER_RE = re.compile(r"\$\{([^{}]+)\}")


class CodeConfigDocument(BaseModel):
    """One config resource file. Owned by the config reader, never shared."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(min_length=1, description="Repo-relative file path.")
    text: str = Field(default="", description="Full file text.")
    profile: str = Field(default="", description="Profile suffix, empty for base.")


class ConfigEntry(BaseModel):
    """One merged config value with provenance. Secrets arrive redacted."""

    model_config = ConfigDict(frozen=True)

    key: str = Field(min_length=1, description="Dotted config key.")
    value: str = Field(description="Redacted value; never a live secret.")
    source_path: str = Field(min_length=1, description="Repo-relative source file.")
    profile: str = Field(default="", description="Profile that supplied it.")
    line: int | None = Field(default=None, description="1-based line, when known.")


def redact_value(key: str, value: str) -> str:
    """Mask secret-shaped values. Non-secrets pass through untouched."""
    if _SECRET_KEY_RE.search(key):
        return "***"
    return value


def parse_properties(text: str) -> list[tuple[str, str, int | None]]:
    """Parse .properties content to (key, value, line) in file order."""
    pairs: list[tuple[str, str, int | None]] = []
    for number, line in enumerate(str(text or "").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("!"):
            continue
        match = _PROP_LINE_RE.match(stripped)
        if match:
            pairs.append((match.group(1), match.group(2), number))
    return pairs


def parse_yaml(text: str) -> list[tuple[str, object]]:
    """Parse YAML content to (dotted key, value) in document order."""
    try:
        document = yaml.safe_load(str(text or ""))
    except yaml.YAMLError:
        return []
    flat: list[tuple[str, object]] = []

    def _flatten(node: object, prefix: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                _flatten(value, f"{prefix}.{key}" if prefix else str(key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                _flatten(value, f"{prefix}[{index}]")
        elif node is not None:
            flat.append((prefix, node))

    _flatten(document, "")
    return [(key, value) for key, value in flat if key]


def order_configs(documents: tuple[CodeConfigDocument, ...]) -> tuple[CodeConfigDocument, ...]:
    """Precedence order for merging: base files first, then profiles alphabetically.

    Read order is alphabetical, which puts application-prod before
    application; merging in that order would let the base clobber the
    profile. Order explicitly so profile-specific values win.
    """
    return tuple(sorted(documents, key=lambda d: (bool(d.profile), d.profile, d.path)))


def merge_configs(documents: tuple[CodeConfigDocument, ...]) -> tuple[ConfigEntry, ...]:
    """Merge config documents in given precedence order. Last write wins per key."""
    merged: dict[str, ConfigEntry] = {}
    for document in documents:
        pairs: list[tuple[str, str, int | None]]
        if document.path.endswith((".yaml", ".yml")):
            pairs = [
                (key, "" if value is None else str(value), None)
                for key, value in parse_yaml(document.text)
            ]
        else:
            pairs = parse_properties(document.text)
        for key, value, line in pairs:
            merged[key] = ConfigEntry(
                key=key,
                value=redact_value(key, value),
                source_path=document.path,
                profile=document.profile,
                line=line,
            )
    return tuple(merged[key] for key in sorted(merged))


def resolve_placeholder(value: str, lookup: dict[str, str]) -> tuple[str, str]:
    """Resolve one placeholder pass. Returns (resolved, reason); reason empty on success."""
    reason = ""

    def _replace(match: re.Match[str]) -> str:
        nonlocal reason
        expression = match.group(1)
        key, separator, default = expression.partition(":")
        if key in lookup:
            return lookup[key]
        if separator:
            return default
        reason = f"unresolved:{key}"
        return match.group(0)

    resolved = _PLACEHOLDER_RE.sub(_replace, value)
    if _PLACEHOLDER_RE.search(resolved):
        return resolved, reason or "nested-unresolved"
    return resolved, reason


__all__ = [
    "CodeConfigDocument",
    "ConfigEntry",
    "SUPPORTS",
    "merge_configs",
    "order_configs",
    "parse_properties",
    "parse_yaml",
    "redact_value",
    "resolve_placeholder",
]


SUPPORTS = CapabilityDescriptor(
    config_formats=("properties", "yaml"),
    kinds=("config-key",),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
