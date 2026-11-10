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


def _strip_userinfo(url: str) -> str:
    """Drop user:pass@ from a URL. Credentials never leave this module."""
    lowered = url.strip()
    scheme, separator, rest = lowered.partition("://")
    if not separator or "@" not in rest.split("?", 1)[0].split("/", 1)[0]:
        return lowered
    hostpart, _, _ = rest.partition("@")
    return f"{scheme}://{rest[len(hostpart) + 1 :]}"


class HostEndpoint(BaseModel):
    """One declared host. TCPS vs TCP decides whether the connection works."""

    model_config = ConfigDict(frozen=True)

    host: str = Field(description="Hostname or IP; never a credential.")
    port: str = Field(default="", description="Declared port; empty when absent.")
    protocol: str = Field(default="", description="Uppercase TNS protocol; empty when unknown.")


class JdbcUrl(BaseModel):
    """One parsed JDBC URL. Multi-host descriptors keep every host.

    hosts preserve declaration order with their protocols; failover and
    load_balance mirror the TNS flags (False when absent).
    """

    model_config = ConfigDict(frozen=True)

    kind: str = Field(description="Datasource kind; other when unrecognized.")
    hosts: tuple[HostEndpoint, ...] = Field(default=(), description="Declared endpoints.")
    database: str = Field(default="", description="Service name, SID, or path database.")
    failover: bool = Field(default=False, description="TNS FAILOVER flag.")
    load_balance: bool = Field(default=False, description="TNS LOAD_BALANCE flag.")


def _endpoint(host: str, port: str, protocol: str = "") -> HostEndpoint | None:
    """One endpoint, or None when the host is blank."""
    name = (host or "").strip()
    if not name:
        return None
    return HostEndpoint(
        host=name, port=(port or "").strip(), protocol=(protocol or "").strip().upper()
    )


_ADDRESS_RE = re.compile(
    r"\(\s*ADDRESS\s*=\s*\(\s*PROTOCOL\s*=\s*([^)]+?)\s*\)"
    r"\(\s*HOST\s*=\s*([^)]+?)\s*\)"
    r"(?:\(\s*PORT\s*=\s*([^)]+?)\s*\))?",
    re.IGNORECASE,
)
_SERVICE_RE = re.compile(r"\(\s*SERVICE_NAME\s*=\s*([^)]+?)\s*\)", re.IGNORECASE)
_SID_RE = re.compile(r"(?<!\w)\(\s*SID\s*=\s*([^)]+?)\s*\)", re.IGNORECASE)
_FLAG_RE_TEMPLATE = r"\(\s*{name}\s*=\s*(on|true|yes)\s*\)"


def _tns_flag(descriptor: str, name: str) -> bool:
    """True when the TNS flag is explicitly enabled."""
    return re.search(_FLAG_RE_TEMPLATE.format(name=name), descriptor, re.IGNORECASE) is not None


def _parse_oracle_descriptor(descriptor: str) -> JdbcUrl:
    """Full TNS descriptor: every ADDRESS, service name or SID, both flags."""
    parsed: list[HostEndpoint] = []
    for match in _ADDRESS_RE.findall(descriptor):
        protocol = match[0] if len(match) > 0 else ""
        host = match[1] if len(match) > 1 else ""
        port = match[2] if len(match) > 2 else ""
        endpoint = _endpoint(host, port, protocol)
        if endpoint is not None:
            parsed.append(endpoint)
    service = _SERVICE_RE.search(descriptor)
    database = service.group(1).strip() if service else ""
    if not database:
        sid = _SID_RE.search(descriptor)
        database = sid.group(1).strip() if sid else ""
    return JdbcUrl(
        kind="oracle",
        hosts=tuple(parsed),
        database=database,
        failover=_tns_flag(descriptor, "FAILOVER"),
        load_balance=_tns_flag(descriptor, "LOAD_BALANCE"),
    )


def parse_jdbc_url(url: str) -> JdbcUrl:
    """Split a JDBC URL into kind, hosts, database, and TNS flags.

    Credentials are stripped before parsing and never returned. TNS-style
    Oracle descriptors (single DESCRIPTION or DESCRIPTION_LIST) keep every
    declared host; anything unrecognized reads as kind other with no hosts.
    """
    text = _strip_userinfo(url or "")
    lowered = text.lower()
    if lowered.startswith("jdbc:oracle:thin:@"):
        descriptor = text[len("jdbc:oracle:thin:@") :].strip()
        descriptor = descriptor[descriptor.find("(") :] if "(" in descriptor else descriptor
        if descriptor.startswith("("):
            return _parse_oracle_descriptor(descriptor)
        tail = descriptor[descriptor.find("@") + 1 :] if "@" in descriptor else descriptor
        tail = tail.split("?", 1)[0]
        if "//" in tail:
            tail = tail.split("//", 1)[1]
        host, _, database = tail.partition("/")
        database, _, _ = database.partition(":")
        parts = host.split(":", 1)
        name = parts[0].strip()
        port = parts[1].strip() if len(parts) > 1 else ""
        endpoint = _endpoint(name, port)
        return JdbcUrl(
            kind="oracle",
            hosts=(endpoint,) if endpoint is not None else (),
            database=database.strip(),
        )
    for prefix, kind in _DATASOURCE_SCHEMES:
        if lowered.startswith(prefix):
            rest = text[len(prefix) :].lstrip("/")
            host, _, path = rest.partition("/")
            segments = path.split(";")
            database = segments[0].split("?", 1)[0]
            for segment in segments[1:]:
                key, _, value = segment.partition("=")
                if key.strip().lower() == "databasename" and value.strip():
                    database = value.strip()
                    break
            parts = host.split(";", 1)[0].split(":", 1)
            name = parts[0].strip()
            port = parts[1].strip() if len(parts) > 1 else ""
            endpoint = _endpoint(name, port)
            return JdbcUrl(
                kind=kind,
                hosts=(endpoint,) if endpoint is not None else (),
                database=database.split("?", 1)[0].strip(),
            )
    return JdbcUrl(kind="other")


def kind_for_driver(class_name: str) -> str:
    """Datasource kind for a driver class. Empty when unknown."""
    lowered = (class_name or "").lower()
    for needle, kind in _DATASOURCE_DRIVERS:
        if needle in lowered:
            return kind
    return ""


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
    "HostEndpoint",
    "JdbcUrl",
    "SUPPORTS",
    "detect_datasources",
    "find_jndi_lookups",
    "kind_for_driver",
    "merge_configs",
    "order_configs",
    "parse_jdbc_url",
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
