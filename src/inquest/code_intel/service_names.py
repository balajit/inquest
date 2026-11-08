"""Service-name extraction. Manifests and config first, never guesses.

Each proposal carries where it was read, so the report shows evidence and
the human decides. The checkout directory name is the last resort: clone
dirs are org/repo, so the slug is usually the service, and it says so.
"""

from __future__ import annotations

import json
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from inquest.code_intel.resources import parse_properties, parse_yaml
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MAX_MANIFEST_BYTES = 131072
_MAX_MANIFEST_FILES = 60


@dataclass(frozen=True)
class ServiceNameProposal:
    """One mined service name with its evidence attached."""

    name: str
    source: str


def _read_text(path: Path) -> str | None:
    """Bounded UTF-8 read. Oversized or unreadable files are skipped."""
    try:
        if path.stat().st_size > _MAX_MANIFEST_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="strict")
    except (OSError, ValueError):
        return None


def _manifests(root: Path) -> list[Path]:
    """Candidate manifest paths, depth-first, capped and quiet."""
    wanted = {
        "pom.xml",
        "package.json",
        "pyproject.toml",
        "setup.py",
        "go.mod",
        "application.properties",
        "application.yml",
        "application.yaml",
        "bootstrap.properties",
        "bootstrap.yml",
        "bootstrap.yaml",
    }
    found: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name not in wanted:
            continue
        found.append(path)
        if len(found) >= _MAX_MANIFEST_FILES:
            break
    return found


def _spring_name(text: str, source: str) -> ServiceNameProposal | None:
    """spring.application.name from properties or yaml config."""
    if source.endswith(".properties"):
        for key, value, _ in parse_properties(text):
            if key.strip() == "spring.application.name" and value.strip():
                return ServiceNameProposal(
                    name=value.strip(), source=f"spring.application.name in {source}"
                )
        return None
    pairs: list[tuple[str, object]] = parse_yaml(text)
    for pair in pairs:
        flat_key: str = pair[0]
        flat_value: object = pair[1]
        if flat_key.strip() == "spring.application.name" and str(flat_value).strip():
            return ServiceNameProposal(
                name=str(flat_value).strip(), source=f"spring.application.name in {source}"
            )
    return None


def _pom_artifact(text: str, source: str) -> ServiceNameProposal | None:
    """Maven artifactId of the project itself, not its parent."""
    try:
        project = ET.fromstring(text)
    except ET.ParseError:
        return None
    namespace = ""
    if project.tag.startswith("{"):
        namespace = project.tag.split("}", 1)[0] + "}"
    artifact = project.find(f"{namespace}artifactId")
    if artifact is not None and artifact.text and artifact.text.strip():
        return ServiceNameProposal(name=artifact.text.strip(), source=f"artifactId in {source}")
    return None


def _json_name(text: str, source: str) -> ServiceNameProposal | None:
    """package.json name field."""
    try:
        body = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(body, dict) and str(body.get("name", "")).strip():
        return ServiceNameProposal(name=str(body["name"]).strip(), source=f"name in {source}")
    return None


def _python_name(text: str, source: str) -> ServiceNameProposal | None:
    """pyproject project name, else setup.py name keyword."""
    if source.endswith(".toml"):
        try:
            body = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, ValueError):
            return None
        project = body.get("project", {})
        if isinstance(project, dict) and str(project.get("name", "")).strip():
            return ServiceNameProposal(
                name=str(project["name"]).strip(), source=f"project.name in {source}"
            )
        return None
    import re

    match = re.search(r"""name\s*=\s*['"]([^'"]+)['"]""", text)
    if match:
        return ServiceNameProposal(name=match.group(1).strip(), source=f"name in {source}")
    return None


def _go_module(text: str, source: str) -> ServiceNameProposal | None:
    """Go module path; the last segment names the service."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("module "):
            module = stripped[len("module ") :].strip().strip('"')
            if module:
                return ServiceNameProposal(name=module.split("/")[-1], source=f"module in {source}")
    return None


_EXTRACTORS = (
    ("application.properties", _spring_name),
    ("application.yml", _spring_name),
    ("application.yaml", _spring_name),
    ("bootstrap.properties", _spring_name),
    ("bootstrap.yml", _spring_name),
    ("bootstrap.yaml", _spring_name),
    ("pom.xml", _pom_artifact),
    ("package.json", _json_name),
    ("pyproject.toml", _python_name),
    ("setup.py", _python_name),
    ("go.mod", _go_module),
)


@traced("code.service_names.extract")
@timed("code.service_names.extract")
def extract_service_names(root: Path) -> tuple[ServiceNameProposal, ...]:
    """Propose service names from manifests. Deduped, evidence attached."""
    proposals: list[ServiceNameProposal] = []
    seen: set[str] = set()
    for path in _manifests(root):
        if not path.is_file():
            continue
        text = _read_text(path)
        if text is None:
            continue
        for filename, extract in _EXTRACTORS:
            if path.name != filename:
                continue
            try:
                proposal = extract(text, path.name)
            except (ValueError, AttributeError):
                proposal = None
            if proposal is not None and proposal.name not in seen:
                seen.add(proposal.name)
                proposals.append(proposal)
            break
    if not proposals and root.name.strip():
        proposals.append(ServiceNameProposal(name=root.name, source="checkout directory name"))
    logger.debug("service names extracted root=%s proposals=%d", root.name, len(proposals))
    return tuple(proposals)


__all__ = ["ServiceNameProposal", "extract_service_names"]
