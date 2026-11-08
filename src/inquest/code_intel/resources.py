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

_DATASOURCE_SCHEMES: tuple[tuple[str, str], ...] = (
    ("jdbc:postgresql:", "postgresql"),
    ("jdbc:oracle:", "oracle"),
    ("jdbc:mysql:", "mysql"),
    ("jdbc:sqlserver:", "mssql"),
    ("postgresql://", "postgresql"),
    ("postgres://", "postgresql"),
    ("mysql://", "mysql"),
    ("mongodb://", "mongodb"),
    ("mongodb+srv://", "mongodb"),
    ("couchbase://", "couchbase"),
    ("couchbases://", "couchbase"),
    ("redis://", "redis"),
    ("rediss://", "redis"),
)
"""Hardcoded URL-scheme table. Narrow by owner decision; grows one row at a time.

The odd mysql entry keeps the table shape uniform (prefix, kind) instead of
special-casing; read it as ("jdbc:mysql:", "mysql").
"""

_DATASOURCE_DRIVERS: tuple[tuple[str, str], ...] = (
    ("oracle.jdbc", "oracle"),
    ("org.postgresql", "postgresql"),
    ("com.mysql", "mysql"),
    ("com.microsoft.sqlserver", "mssql"),
    ("django.db.backends.postgresql", "postgresql"),
    ("django.db.backends.oracle", "oracle"),
    ("django.db.backends.mysql", "mysql"),
    ("django.db.backends.sqlserver", "mssql"),
    ("django.db.backends.mssql", "mssql"),
)
"""Driver-class substrings. Values carry these; keys rarely do."""

_DATASOURCE_KEYS: tuple[tuple[str, str], ...] = (
    ("dynamodb", "dynamodb"),
    ("cassandra", "cassandra"),
    ("elasticsearch", "elasticsearch"),
)
"""Key-name substrings for schemeless services. Values stay unread."""

_JNDI_KEY_RE = re.compile(r"(jndi[-_]?name|jndiName)", re.IGNORECASE)
"""Keys naming a JNDI datasource. Values stay unread beyond the name."""

_JNDI_ATTR_RE = re.compile(r'jndi-name\s*=\s*"([^"]+)"')
"""jee:jndi-lookup attributes in Spring XML. Names only, never credentials."""


def find_jndi_lookups(text: str) -> tuple[str, ...]:
    """JNDI names from Spring XML. Sorted, deduped, bounded by the caller."""
    return tuple(sorted({name.strip() for name in _JNDI_ATTR_RE.findall(text) if name.strip()}))


_DATASOURCE_KEY_RE = re.compile(
    r"(datasource|data-source|jdbc|r2dbc|db[_-]?url|database[_-]?url)", re.IGNORECASE
)
"""Keys worth an unrecognized-scheme look. Anything else is not our business."""


class DatasourceFinding(BaseModel):
    """One detected datasource kind. Key only, never the connection value."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(description="postgresql, oracle, ..., elasticsearch.")
    key: str = Field(description="Config key that produced the finding.")
    signal: str = Field(description="url, driver, or key.")


def _scheme_token(value: str) -> str:
    """Scheme-like prefix of a value, or empty when there is none."""
    lowered = value.strip().lower()
    if lowered.startswith("jdbc:"):
        rest = lowered[len("jdbc:") :]
        head = rest.split(":", 1)[0]
        return f"jdbc:{head}:" if head else ""
    if "://" in lowered:
        return lowered.split("://", 1)[0] + "://"
    return ""


def _resolve_default(value: str) -> str:
    """Best-effort placeholder resolution with an empty lookup: defaults win."""
    if "${" not in value:
        return value
    resolved, _ = resolve_placeholder(value, {})
    return resolved


def detect_datasources(
    pairs: list[tuple[str, str]],
) -> tuple[tuple[DatasourceFinding, ...], tuple[str, ...]]:
    """Findings plus unrecognized scheme tokens. Kinds and keys only, never values.

    Redacted ("***") values contribute nothing; key-name signals still fire
    because they never needed the value. Unrecognized schemes are reported
    only for datasource-shaped keys, so random URLs stay out of the report.
    """
    findings: dict[tuple[str, str, str], DatasourceFinding] = {}
    unknown: set[str] = set()
    for key, raw_value in pairs:
        if _JNDI_KEY_RE.search(key):
            name = _resolve_default(raw_value).strip()
            if name and name != "***":
                findings[("jndi", key, "jndi")] = DatasourceFinding(
                    kind="jndi", key=key, signal="jndi"
                )
            continue
        lowered_key = key.lower()
        value = _resolve_default(raw_value).strip()
        if not value or value == "***":
            matched_key = next(
                (kind for needle, kind in _DATASOURCE_KEYS if needle in lowered_key), ""
            )
            if matched_key:
                findings[(matched_key, key, "key")] = DatasourceFinding(
                    kind=matched_key, key=key, signal="key"
                )
            continue
        lowered_value = value.lower()
        scheme_hit = next(
            (kind for prefix, kind in _DATASOURCE_SCHEMES if lowered_value.startswith(prefix)),
            "",
        )
        if scheme_hit:
            findings[(scheme_hit, key, "url")] = DatasourceFinding(
                kind=scheme_hit, key=key, signal="url"
            )
            continue
        driver_hit = next(
            (kind for needle, kind in _DATASOURCE_DRIVERS if needle in lowered_value), ""
        )
        if driver_hit:
            findings[(driver_hit, key, "driver")] = DatasourceFinding(
                kind=driver_hit, key=key, signal="driver"
            )
            continue
        matched_key = next((kind for needle, kind in _DATASOURCE_KEYS if needle in lowered_key), "")
        if matched_key:
            findings[(matched_key, key, "key")] = DatasourceFinding(
                kind=matched_key, key=key, signal="key"
            )
            continue
        if _DATASOURCE_KEY_RE.search(key):
            token = _scheme_token(value)
            if token:
                unknown.add(token)
    ordered = sorted(findings.values(), key=lambda f: (f.kind, f.key, f.signal))
    return tuple(ordered), tuple(sorted(unknown))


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
    "DatasourceFinding",
    "SUPPORTS",
    "detect_datasources",
    "merge_configs",
    "order_configs",
    "parse_properties",
    "parse_yaml",
    "redact_value",
    "resolve_placeholder",
]


SUPPORTS = CapabilityDescriptor(
    config_formats=("properties", "yaml"),
    datasources=(
        "cassandra",
        "couchbase",
        "dynamodb",
        "elasticsearch",
        "mongodb",
        "mssql",
        "mysql",
        "oracle",
        "postgresql",
        "redis",
    ),
    kinds=("config-key", "datasource"),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
