"""Named datasource declarations. Bean ids and config keys, verbatim.

A checkout names its datasources three ways: Spring XML beans carrying a
driver class or JDBC URL, jee:jndi-lookup names paired to those beans by
id, and config keys ending in .url with JDBC values. Names stay verbatim
(the estate's own vocabulary); the JDBC string contributes kind, host,
and database through parse_jdbc_url. Comments never mine: XML comments
are stripped before any regex runs.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.resources import (
    HostEndpoint,
    kind_for_driver,
    parse_jdbc_url,
    parse_properties,
    parse_yaml,
)
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MAX_BYTES = 131072
"""Per-file read cap. Larger files are skipped, not truncated."""

_MAX_FILES = 60
"""Files per checkout. Counted, never all of them."""

_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_PREFIX_RE = re.compile(r"<(/?)[A-Za-z_][\w.-]*:")
_JNDI_ID_RE = re.compile(
    r'<(?:jee:)?jndi-lookup\b[^>]*\bid\s*=\s*"([^"]+)"'
    r'[^>]*jndi-name\s*=\s*"([^"]+)"'
)
_JNDI_ID_REV_RE = re.compile(
    r'<(?:jee:)?jndi-lookup\b[^>]*\bjndi-name\s*=\s*"([^"]+)"'
    r'[^>]*\bid\s*=\s*"([^"]+)"'
)


class NamedDatasource(BaseModel):
    """One datasource declaration with its parsed JDBC facts."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Verbatim bean id, JNDI name, or config key.")
    kind: str = Field(default="", description="Datasource kind; empty when unknown.")
    hosts: tuple[HostEndpoint, ...] = Field(
        default=(), description="Declared endpoints in order, protocol included."
    )
    database: str = Field(default="", description="Parsed database; empty when absent.")
    failover: bool = Field(default=False, description="TNS FAILOVER flag.")
    load_balance: bool = Field(default=False, description="TNS LOAD_BALANCE flag.")
    source: str = Field(min_length=1, description="Repo-relative file plus construct.")


def _jdbc_facts(url: str, driver: str) -> tuple[str, tuple[HostEndpoint, ...], str, bool, bool]:
    """Kind, hosts, database, and flags from a URL, falling back to the driver class."""
    if url:
        parsed = parse_jdbc_url(url)
        kind = parsed.kind if parsed.kind not in ("", "other") else kind_for_driver(driver)
        return kind, parsed.hosts, parsed.database, parsed.failover, parsed.load_balance
    return kind_for_driver(driver), (), "", False, False


def _strip_comments(text: str) -> str:
    """Remove XML comments. Commented-out wiring is not wiring."""
    return _COMMENT_RE.sub("", text or "")


def _bean_drivers(text: str) -> dict[str, tuple[str, str]]:
    """Bean id to (driver class, url) from Spring XML. Comments stripped first.

    Element namespace prefixes are dropped because checked-in Spring XML
    routinely uses unbound prefixes (jee:) that would otherwise fail the
    parse; attribute prefixes (p:) are read by local name already.
    """
    found: dict[str, tuple[str, str]] = {}
    try:
        root = ET.fromstring(_PREFIX_RE.sub(r"<\1", _strip_comments(text)))
    except ET.ParseError:
        return found
    for bean in root.iter():
        if not bean.tag.endswith("bean"):
            continue
        bean_id = (bean.get("id") or bean.get("name") or "").strip()
        if not bean_id:
            continue
        driver, url = "", ""
        for key, value in bean.attrib.items():
            local = key.split("}", 1)[-1]
            if local == "driverClassName" and not driver:
                driver = (value or "").strip()
            if local in ("url", "jdbcUrl") and not url:
                url = (value or "").strip()
        for prop in bean.iter():
            if not prop.tag.endswith("property"):
                continue
            pname = prop.get("name") or ""
            pvalue = (prop.get("value") or "").strip()
            if pname == "driverClassName" and pvalue and not driver:
                driver = pvalue
            if pname in ("url", "jdbcUrl") and pvalue and not url:
                url = pvalue
        if driver or url:
            found[bean_id] = (driver, url)
    return found


def _jndi_names(text: str) -> dict[str, str]:
    """Lookup id to JNDI name. Comments stripped first."""
    clean = _strip_comments(text)
    pairs: dict[str, str] = {}
    for match in _JNDI_ID_RE.finditer(clean):
        if match.group(1).strip() and match.group(2).strip():
            pairs[match.group(1).strip()] = match.group(2).strip()
    for match in _JNDI_ID_REV_RE.finditer(clean):
        if match.group(1).strip() and match.group(2).strip():
            pairs[match.group(2).strip()] = match.group(1).strip()
    return pairs


def _named_from_xml(text: str, source: str) -> list[NamedDatasource]:
    """JNDI names paired to same-id beans; unpaired beans by their own id."""
    beans = _bean_drivers(text)
    lookups = _jndi_names(text)
    out: list[NamedDatasource] = []
    seen: set[str] = set()
    for lookup_id, jndi_name in lookups.items():
        driver, url = beans.get(lookup_id, ("", ""))
        kind, hosts, database, failover, load_balance = _jdbc_facts(url, driver)
        out.append(
            NamedDatasource(
                name=jndi_name,
                kind=kind,
                hosts=hosts,
                database=database,
                failover=failover,
                load_balance=load_balance,
                source=f"{source} jndi-lookup:{lookup_id}",
            )
        )
        seen.add(lookup_id)
    for bean_id, (driver, url) in beans.items():
        if bean_id in seen:
            continue
        kind, hosts, database, failover, load_balance = _jdbc_facts(url, driver)
        out.append(
            NamedDatasource(
                name=bean_id,
                kind=kind,
                hosts=hosts,
                database=database,
                failover=failover,
                load_balance=load_balance,
                source=f"{source} bean:{bean_id}",
            )
        )
    return out


def _named_from_config(text: str, source: str, is_properties: bool) -> list[NamedDatasource]:
    """Verbatim config keys ending in .url with JDBC values."""
    pairs: list[tuple[str, str]]
    if is_properties:
        pairs = [(key, value) for key, value, _ in parse_properties(text)]
    else:
        pairs = [(key, "" if value is None else str(value)) for key, value in parse_yaml(text)]
    out: list[NamedDatasource] = []
    for key, value in pairs:
        if not key.lower().endswith(".url"):
            continue
        parsed = parse_jdbc_url(value)
        if parsed.kind in ("", "other"):
            continue
        out.append(
            NamedDatasource(
                name=key.strip(),
                kind=parsed.kind,
                hosts=parsed.hosts,
                database=parsed.database,
                failover=parsed.failover,
                load_balance=parsed.load_balance,
                source=f"{source} key:{key.strip()}",
            )
        )
    return out


def _read_text(path: Path) -> str | None:
    """Bounded UTF-8 read. Oversized or unreadable files are skipped."""
    try:
        if path.stat().st_size > _MAX_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="strict")
    except (OSError, ValueError):
        return None


@traced("code.spring.datasources.extract")
@timed("code.spring.datasources.extract")
def extract_named_datasources(root: Path) -> tuple[NamedDatasource, ...]:
    """Named datasource declarations under root. Deduped by name, evidence attached."""
    logger.debug("named datasource discovery requested root=%s", root.name)
    found: dict[str, NamedDatasource] = {}
    try:
        candidates = sorted(root.rglob("*"))
    except OSError:
        logger.debug("named datasource walk failed root=%s", root.name, exc_info=True)
        return ()
    files = 0
    for path in candidates:
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        is_xml = suffix == ".xml"
        is_props = suffix == ".properties"
        is_yaml = suffix in (".yml", ".yaml")
        if not (is_xml or is_props or is_yaml):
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
            if is_xml:
                proposals = _named_from_xml(text, relative)
            else:
                proposals = _named_from_config(text, relative, is_props)
        except (ValueError, AttributeError):
            continue
        for proposal in proposals:
            found.setdefault(proposal.name, proposal)
    logger.debug("named datasources extracted root=%s names=%d", root.name, len(found))
    return tuple(found.values())


__all__ = ["NamedDatasource", "extract_named_datasources"]
