"""Service-name extraction. Manifests and config propose, nothing is guessed.

Each proposal carries where it was read, so the report shows evidence and
the human decides. No manifests means no proposals: the checkout directory
name and unresolved placeholders are never presented as services.
Synthetic values (unresolved ${...} placeholders, com.example samples)
are discarded with a logged reason.
"""

from __future__ import annotations

import json
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from inquest.code_intel.build.gradle import parse_build_identity, parse_settings_name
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


@dataclass(frozen=True)
class ProvidesProposal:
    """One mined library coordinate with its evidence attached."""

    coordinate: str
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
        "settings.gradle",
        "settings.gradle.kts",
        "build.gradle",
        "build.gradle.kts",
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


def _gradle_project_name(text: str, source: str) -> ServiceNameProposal | None:
    """rootProject.name in settings.gradle. Modules resolve per directory."""
    name = parse_settings_name(text)
    if name:
        return ServiceNameProposal(name=name, source=f"rootProject.name in {source}")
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
    ("settings.gradle", _gradle_project_name),
    ("settings.gradle.kts", _gradle_project_name),
)


def _synthetic_reason(name: str) -> str:
    """Why a mined name is discarded. Empty means the name is genuine."""
    stripped = name.strip()
    if not stripped:
        return "blank"
    if "${" in stripped:
        return "unresolved-placeholder"
    if stripped == "com.example" or stripped.startswith(("com.example.", "com.example:")):
        return "synthetic-sample"
    return ""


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
                reason = _synthetic_reason(proposal.name)
                if reason:
                    logger.debug(
                        "service name discarded root=%s value=%s reason=%s source=%s",
                        root.name,
                        proposal.name,
                        reason,
                        proposal.source,
                    )
                    continue
                seen.add(proposal.name)
                proposals.append(proposal)
            break
    logger.debug("service names extracted root=%s proposals=%d", root.name, len(proposals))
    return tuple(proposals)


def _pom_coordinates(text: str, source: str) -> ProvidesProposal | None:
    """Maven groupId:artifactId of the project itself, else bare artifactId."""
    try:
        project = ET.fromstring(text)
    except ET.ParseError:
        return None
    namespace = ""
    if project.tag.startswith("{"):
        namespace = project.tag.split("}", 1)[0] + "}"
    artifact = project.find(f"{namespace}artifactId")
    if artifact is None or not (artifact.text or "").strip():
        return None
    group = project.find(f"{namespace}groupId")
    group_text = (group.text or "").strip() if group is not None else ""
    if not group_text:
        parent = project.find(f"{namespace}parent")
        if parent is not None:
            parent_group = parent.find(f"{namespace}groupId")
            if parent_group is not None:
                group_text = (parent_group.text or "").strip()
    artifact_id = (artifact.text or "").strip()
    coordinate = f"{group_text}:{artifact_id}" if group_text else artifact_id
    return ProvidesProposal(coordinate=coordinate, source=f"coordinates in {source}")


def _npm_name(text: str, source: str) -> ProvidesProposal | None:
    """package.json name field."""
    try:
        body = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(body, dict) and str(body.get("name", "")).strip():
        return ProvidesProposal(coordinate=str(body["name"]).strip(), source=f"name in {source}")
    return None


def _go_module_path(text: str, source: str) -> ProvidesProposal | None:
    """Go module path in full; the service-name miner keeps only the last segment."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("module "):
            module = stripped[len("module ") :].strip().strip('"')
            if module:
                return ProvidesProposal(coordinate=module, source=f"module in {source}")
    return None


_PROVIDES_EXTRACTORS = (
    ("pom.xml", _pom_coordinates),
    ("package.json", _npm_name),
    ("go.mod", _go_module_path),
)


@traced("code.service_names.provides")
@timed("code.service_names.provides")
def extract_provides(root: Path) -> tuple[ProvidesProposal, ...]:
    """Propose library coordinates from manifests. Deduped, evidence attached.

    The synthetic gate matches service names: unresolved placeholders and
    sample coordinates are discarded with a logged reason, never proposed.
    """
    proposals: list[ProvidesProposal] = []
    seen: set[str] = set()
    for path in _manifests(root):
        if not path.is_file():
            continue
        text = _read_text(path)
        if text is None:
            continue
        if path.name in ("build.gradle", "build.gradle.kts"):
            group, artifact = parse_build_identity(text, path.parent.name)
            if artifact:
                coordinate = f"{group}:{artifact}" if group else artifact
                proposal: ProvidesProposal | None = ProvidesProposal(
                    coordinate=coordinate, source=f"group in {path.name}"
                )
            else:
                proposal = None
        else:
            proposal = None
            for filename, extract in _PROVIDES_EXTRACTORS:
                if path.name != filename:
                    continue
                try:
                    proposal = extract(text, path.name)
                except (ValueError, AttributeError):
                    proposal = None
                break
        if proposal is not None and proposal.coordinate not in seen:
            reason = _synthetic_reason(proposal.coordinate)
            if reason:
                logger.debug(
                    "provides coordinate discarded root=%s value=%s reason=%s source=%s",
                    root.name,
                    proposal.coordinate,
                    reason,
                    proposal.source,
                )
                continue
            seen.add(proposal.coordinate)
            proposals.append(proposal)
    logger.debug("provides extracted root=%s proposals=%d", root.name, len(proposals))
    return tuple(proposals)


__all__ = ["ProvidesProposal", "ServiceNameProposal", "extract_provides", "extract_service_names"]
