"""Cloud Foundry manifest parsing. App identity plus bound services.

manifest.yml declares the deployable units: application names, droplet
paths (module directories), health-check endpoints (route signals for the
service/library split), and bound service instances. Parsing is pure and
bounded; multi-document files read every document, oversized or invalid
files read as empty with a logged reason.
"""

from __future__ import annotations

from pathlib import Path

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MAX_MANIFEST_BYTES = 131072
"""Per-file read cap. Larger manifests are skipped, not truncated."""

_MAX_MANIFEST_FILES = 20
"""Manifest files per checkout. Counted, never all of them."""


class CfApplication(BaseModel):
    """One deployed application in a manifest. Names only, never credentials."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Application name; the routable unit.")
    path: str = Field(default="", description="Droplet path; the owning module directory.")
    health_check_type: str = Field(
        default="", description="http, port, or process; route signal only when http."
    )
    health_check_endpoint: str = Field(
        default="", description="HTTP health endpoint; the route-exposed signal."
    )
    services: tuple[str, ...] = Field(default=(), description="Bound service instance names.")


class CfManifest(BaseModel):
    """One manifest file with its applications. Provenance is the repo path."""

    model_config = ConfigDict(frozen=True)

    source_path: str = Field(min_length=1, description="Repo-relative manifest path.")
    applications: tuple[CfApplication, ...] = Field(default=())


def _application(raw: object) -> CfApplication | None:
    """One applications[] entry. Blank names and non-maps are skipped."""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name", "") or "").strip()
    if not name:
        return None
    check_type = str(
        raw.get("health-check-type", "") or raw.get("health_check_type", "") or ""
    ).strip()
    endpoint = str(
        raw.get("health-check-http-endpoint", "") or raw.get("health-check-endpoint", "") or ""
    ).strip()
    services = raw.get("services", [])
    bound = (
        tuple(str(item).strip() for item in services if str(item).strip())
        if isinstance(services, list)
        else ()
    )
    return CfApplication(
        name=name,
        path=str(raw.get("path", "") or "").strip(),
        health_check_type=check_type,
        health_check_endpoint=endpoint if check_type in ("", "http") else "",
        services=bound,
    )


def parse_cf_manifest_text(text: str, source_path: str) -> CfManifest:
    """Parse one manifest's text. Invalid YAML reads as no applications."""
    try:
        documents = list(yaml.safe_load_all(text or ""))
    except yaml.YAMLError:
        logger.debug("cf manifest unparseable source=%s", source_path, exc_info=True)
        return CfManifest(source_path=source_path)
    applications: list[CfApplication] = []
    for document in documents:
        if not isinstance(document, dict):
            continue
        raw_apps = document.get("applications", [])
        if not isinstance(raw_apps, list):
            continue
        for raw in raw_apps:
            try:
                application = _application(raw)
            except (ValueError, AttributeError):
                application = None
            if application is not None:
                applications.append(application)
    return CfManifest(source_path=source_path, applications=tuple(applications))


@traced("code.cloud.cf.manifests")
@timed("code.cloud.cf.manifests")
def parse_cf_manifests(root: Path) -> tuple[CfManifest, ...]:
    """Parse every manifest.yml/yaml under root. Repo-relative source paths."""
    logger.debug("cf manifest discovery requested root=%s", root.name)
    manifests: list[CfManifest] = []
    try:
        candidates = sorted(root.rglob("*"))
    except OSError:
        logger.debug("cf manifest walk failed root=%s", root.name, exc_info=True)
        return ()
    for path in candidates:
        if not path.is_file() or path.name not in ("manifest.yml", "manifest.yaml"):
            continue
        if len(manifests) >= _MAX_MANIFEST_FILES:
            break
        try:
            if path.stat().st_size > _MAX_MANIFEST_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="strict")
        except (OSError, ValueError):
            continue
        try:
            relative = str(path.relative_to(root))
        except ValueError:
            continue
        manifest = parse_cf_manifest_text(text, relative)
        if manifest.applications:
            manifests.append(manifest)
    logger.debug("cf manifests parsed root=%s manifests=%d", root.name, len(manifests))
    return tuple(manifests)


__all__ = ["CfApplication", "CfManifest", "parse_cf_manifest_text", "parse_cf_manifests"]
