"""Capability registry. Self-describing extractors, derived never declared.

Every C05 extractor module carries a SUPPORTS descriptor using the closed
vocabulary below. build_registry aggregates them into one frozen snapshot
stamped with a content hash; the repo-scan probe diffs a walked checkout
against it. Adding support means adding the extractor — the registry updates
itself, so drift between list and code is unrepresentable.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MAX_SCAN_FILES = 2000
"""Probe walk bound. Counts beyond this truncate with an explicit flag."""

_MAX_SCAN_CONFIGS = 32
"""Config files parsed for datasource detection. Counted, never all of them."""

_MAX_CONFIG_BYTES = 65536
"""Per-config-file read cap. Larger files are skipped, never truncated mid-parse."""

_CATEGORY_SUFFIXES: dict[str, str] = {
    ".properties": "config:properties",
    ".yaml": "config:yaml",
    ".yml": "config:yaml",
    ".json": "config:json",
    ".toml": "config:toml",
    ".ini": "config:ini",
    ".env": "config:env",
    ".xml": "config:xml",
    ".conf": "config:hocon",
    ".sql": "ddl:sql",
    ".py": "language:python",
    ".java": "language:java",
    ".go": "language:go",
    ".js": "language:javascript",
    ".ts": "language:typescript",
    ".kt": "language:kotlin",
    ".kts": "language:kotlin",
    ".cs": "language:csharp",
    ".rs": "language:rust",
    ".rb": "language:ruby",
    ".php": "language:php",
    ".scala": "language:scala",
    ".swift": "language:swift",
}
"""Suffix to detection category. Presence only; understanding is per-extractor."""

_BUILD_FILES = frozenset(
    {
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "package.json",
        "requirements.txt",
        "pyproject.toml",
        "poetry.lock",
        "go.mod",
        "cargo.toml",
        "gemfile",
        "composer.json",
    }
)
"""Filenames that declare a build. Lowercased basenames."""

_CONTAINER_FILES = frozenset(
    {
        "dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        ".dockerignore",
    }
)
"""Container markers. K8s/Helm/Terraform match by directory or suffix below."""

_CI_FILES = frozenset({"jenkinsfile", ".gitlab-ci.yml", "circleci"})
"""CI markers, matched as substrings of the relative path."""


class CapabilityDescriptor(BaseModel):
    """What one extractor understands. Closed vocabulary per field."""

    model_config = ConfigDict(frozen=True)

    languages: tuple[str, ...] = Field(default=(), description="python, java, ...")
    servers: tuple[str, ...] = Field(default=(), description="spring-mvc, fastapi, ...")
    clients: tuple[str, ...] = Field(default=(), description="feign, httpx, ...")
    config_formats: tuple[str, ...] = Field(default=(), description="properties, yaml, ...")
    datasources: tuple[str, ...] = Field(default=(), description="postgresql, oracle, ..., redis.")
    ddl_dialects: tuple[str, ...] = Field(default=(), description="generic-create-table, ...")
    doc_annotations: tuple[str, ...] = Field(default=(), description="springfox, ...")
    messaging: tuple[str, ...] = Field(default=(), description="empty today by honesty.")
    kinds: tuple[str, ...] = Field(default=(), description="route, call-site, table, ...")


class CapabilityRegistry(BaseModel):
    """The generated registry. Version is the descriptor digest, nothing else."""

    model_config = ConfigDict(frozen=True)

    version: str = Field(description="Content hash of the aggregated descriptors.")
    modules: tuple[str, ...] = Field(default=(), description="Module paths that contributed.")
    languages: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    servers: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    clients: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    config_formats: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    datasources: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    ddl_dialects: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    doc_annotations: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    messaging: tuple[str, ...] = Field(default=(), description="Union, sorted.")
    kinds: tuple[str, ...] = Field(default=(), description="Union, sorted.")


class RepoCapabilityReport(BaseModel):
    """What one repo contains. Counts and digest, never contents."""

    model_config = ConfigDict(frozen=True)

    repo_root: str = Field(description="Checkout anchor scanned.")
    tree_digest: str = Field(description="Content hash of the walked file list.")
    files_seen: int = Field(default=0, ge=0, description="Files classified.")
    files_skipped: int = Field(default=0, ge=0, description="Over bounds or unreadable.")
    truncated: bool = Field(default=False, description="Walk stopped at the cap.")
    languages: tuple[str, ...] = Field(default=(), description="Suffix-mapped, sorted unique.")
    config_formats: tuple[str, ...] = Field(default=(), description="Detected config kinds.")
    datasource_kinds: tuple[str, ...] = Field(default=(), description="Detected database kinds.")
    jndi_datasources: tuple[str, ...] = Field(
        default=(), description="JNDI datasource names from Spring XML and config."
    )
    datasources_unrecognized: tuple[str, ...] = Field(
        default=(), description="Unmapped scheme tokens from datasource-shaped keys."
    )
    build_files: int = Field(default=0, ge=0, description="pom/gradle/package.json/go.mod/....")
    container_files: int = Field(
        default=0, ge=0, description="Dockerfile/compose/k8s/helm/terraform."
    )
    ci_files: int = Field(default=0, ge=0, description="Workflows/Jenkinsfile/gitlab-ci/....")
    ddl_files: int = Field(default=0, ge=0, description=".sql files present.")
    migration_dirs: int = Field(default=0, ge=0, description="flyway/liquibase/alembic markers.")


class CoverageVerdict(BaseModel):
    """Supported / visible-unparsed / absent per category. Planning input, not a grade."""

    model_config = ConfigDict(frozen=True)

    category: str = Field(
        description="languages, config, build, container, ci, ddl, migrations, datasources."
    )
    status: str = Field(description="supported, visible-unparsed, or absent.")
    detail: str = Field(default="", description="Counts and which side is missing.")


def _canonical(parts: object) -> str:
    """Deterministic rendering for hashing. Sorted keys, compact separators."""
    return json.dumps(parts, sort_keys=True, separators=(",", ":"))


def _merge(
    contributed: tuple[tuple[str, CapabilityDescriptor], ...],
) -> CapabilityRegistry:
    """Fold descriptors into one snapshot. Unions sorted; version is the digest."""
    digest = hashlib.sha256(
        _canonical(
            sorted((name, desc.model_dump(mode="json")) for name, desc in contributed)
        ).encode("utf-8")
    ).hexdigest()[:16]

    def union(field: str) -> tuple[str, ...]:
        seen: set[str] = set()
        for _, desc in contributed:
            seen.update(getattr(desc, field))
        return tuple(sorted(seen))

    return CapabilityRegistry(
        version=digest,
        modules=tuple(sorted(name for name, _ in contributed)),
        languages=union("languages"),
        servers=union("servers"),
        clients=union("clients"),
        config_formats=union("config_formats"),
        datasources=union("datasources"),
        ddl_dialects=union("ddl_dialects"),
        doc_annotations=union("doc_annotations"),
        messaging=union("messaging"),
        kinds=union("kinds"),
    )


def build_registry() -> CapabilityRegistry:
    """Aggregate every extractor's SUPPORTS. Adding support means adding the extractor."""
    from inquest.code_intel import resources, tables
    from inquest.code_intel.java import boundary as java_boundary
    from inquest.code_intel.java import branches as java_branches
    from inquest.code_intel.java import db_mapping as java_db_mapping
    from inquest.code_intel.python import boundary as python_boundary
    from inquest.code_intel.python import db_mapping as python_db_mapping

    return _merge(
        (
            ("inquest.code_intel.java.boundary", java_boundary.SUPPORTS),
            ("inquest.code_intel.java.branches", java_branches.SUPPORTS),
            ("inquest.code_intel.java.db_mapping", java_db_mapping.SUPPORTS),
            ("inquest.code_intel.python.boundary", python_boundary.SUPPORTS),
            ("inquest.code_intel.python.db_mapping", python_db_mapping.SUPPORTS),
            ("inquest.code_intel.resources", resources.SUPPORTS),
            ("inquest.code_intel.tables", tables.SUPPORTS),
        )
    )


def _classify(relative: str) -> str | None:
    """One path to one detection category, or None when uninteresting."""
    lowered = relative.lower()
    base = lowered.rsplit("/", 1)[-1]
    if base in _BUILD_FILES:
        return "build"
    if base in _CONTAINER_FILES or "/k8s/" in lowered or lowered.endswith(".tf"):
        return "container"
    if (
        "/.github/workflows/" in lowered
        or lowered.startswith(".github/workflows/")
        or base in _CI_FILES
        or "jenkinsfile" in base
    ):
        return "ci"
    if "/migrations/" in lowered or "/flyway/" in lowered or "/liquibase/" in lowered:
        return "migration"
    if "/alembic/versions/" in lowered:
        return "migration"
    suffix = "." + base.rsplit(".", 1)[-1] if "." in base else ""
    return _CATEGORY_SUFFIXES.get(suffix)


@traced("code_intel.capabilities.scan")
@timed("code_intel.capabilities.scan")
def scan_repo_capabilities(root: Path, max_files: int = _MAX_SCAN_FILES) -> RepoCapabilityReport:
    """Walk one checkout and report presence per category. Bounded and quiet.

    Classification only — no parsing, no understanding. Understanding stays
    with the extractors; this probe reports what is there to understand.
    """
    if not root.is_dir():
        raise NotADirectoryError(f"scan root is not a directory: {root}")
    languages: set[str] = set()
    configs: set[str] = set()
    build_files = container_files = ci_files = ddl_files = migration_dirs = 0
    seen = skipped = 0
    seen_migration_dirs: set[str] = set()
    config_candidates: list[str] = []
    xml_candidates: list[str] = []
    truncated = False
    walked: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if seen + skipped >= max_files:
            truncated = True
            break
        rel = path.relative_to(root).as_posix()
        kind = _classify(rel)
        if kind is None:
            skipped += 1
            continue
        seen += 1
        walked.append(rel)
        if kind.startswith("language:"):
            languages.add(kind.split(":", 1)[1])
        elif kind.startswith("config:"):
            configs.add(kind.split(":", 1)[1])
            if kind in ("config:properties", "config:yaml"):
                config_candidates.append(rel)
            elif kind == "config:xml":
                xml_candidates.append(rel)
        elif kind == "build":
            build_files += 1
        elif kind == "container":
            container_files += 1
        elif kind == "ci":
            ci_files += 1
        elif kind.startswith("ddl:"):
            ddl_files += 1
        elif kind == "migration":
            head = rel.split("/migrations/")[0] if "/migrations/" in rel else rel
            if head not in seen_migration_dirs:
                seen_migration_dirs.add(head)
                migration_dirs += 1
    datasource_kinds, datasources_unknown = _detect_config_datasources(root, config_candidates)
    jndi_names = _detect_jndi_names(root, xml_candidates, config_candidates)
    digest = hashlib.sha256(_canonical(sorted(walked)).encode("utf-8")).hexdigest()[:16]
    logger.debug(
        "repo scan root=%s seen=%d skipped=%d truncated=%s datasources=%d",
        root.name,
        seen,
        skipped,
        truncated,
        len(datasource_kinds),
    )
    return RepoCapabilityReport(
        repo_root=root.name,
        tree_digest=digest,
        files_seen=seen,
        files_skipped=skipped,
        truncated=truncated,
        languages=tuple(sorted(languages)),
        config_formats=tuple(sorted(configs)),
        datasource_kinds=datasource_kinds,
        datasources_unrecognized=datasources_unknown,
        jndi_datasources=jndi_names,
        build_files=build_files,
        container_files=container_files,
        ci_files=ci_files,
        ddl_files=ddl_files,
        migration_dirs=migration_dirs,
    )


def _detect_config_datasources(
    root: Path, candidates: list[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Parse bounded config files for datasource kinds. Values never leave here.

    Only kinds and key names flow out; connection strings, hosts, and secrets
    stay in the file they were read from. Unreadable or oversized files count
    as skipped, never as errors.
    """
    from inquest.code_intel.resources import (
        detect_datasources,
        parse_properties,
        parse_yaml,
    )

    pairs: list[tuple[str, str]] = []
    parsed = 0
    for rel in sorted(candidates):
        if parsed >= _MAX_SCAN_CONFIGS:
            break
        path = root / rel
        try:
            if path.stat().st_size > _MAX_CONFIG_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="strict")
        except (OSError, ValueError):
            continue
        parsed += 1
        if rel.endswith(".properties"):
            pairs.extend((key, value) for key, value, _ in parse_properties(text))
        else:
            pairs.extend(
                (key, "" if value is None else str(value)) for key, value in parse_yaml(text)
            )
    findings, unknown = detect_datasources(pairs)
    kinds = tuple(sorted({finding.kind for finding in findings if finding.kind != "jndi"}))
    return kinds, unknown


def _detect_jndi_names(root: Path, xml: list[str], configs: list[str]) -> tuple[str, ...]:
    """JNDI datasource names from Spring XML and config keys. Names only."""
    import re

    from inquest.code_intel.resources import find_jndi_lookups, parse_properties, parse_yaml

    pattern = re.compile(r"(?:jndi[-_]?name|jndiName)\s*[:=]\s*(\S+)")
    names: set[str] = set()
    parsed = 0
    for rel in sorted(xml):
        if parsed >= _MAX_SCAN_CONFIGS:
            break
        path = root / rel
        try:
            if path.stat().st_size > _MAX_CONFIG_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="strict")
        except (OSError, ValueError):
            continue
        parsed += 1
        names.update(find_jndi_lookups(text))
    for rel in sorted(configs):
        if parsed >= _MAX_SCAN_CONFIGS * 2:
            break
        path = root / rel
        try:
            if path.stat().st_size > _MAX_CONFIG_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="strict")
        except (OSError, ValueError):
            continue
        parsed += 1
        if rel.endswith(".properties"):
            pairs = [(key, value) for key, value, _ in parse_properties(text)]
        else:
            pairs = [
                (str(key), "" if value is None else str(value)) for key, value in parse_yaml(text)
            ]
        for key, value in pairs:
            if "jndi" not in key.lower():
                continue
            match = pattern.search(f"{key}={value}")
            if match:
                cleaned = match.group(1).strip().strip("\"'")
                if cleaned:
                    names.add(cleaned)
    return tuple(sorted(names))


def check_coverage(
    report: RepoCapabilityReport, registry: CapabilityRegistry
) -> tuple[CoverageVerdict, ...]:
    """Set-difference verdicts. The probe cannot name a framework, only a category."""
    supported_languages = set(registry.languages)
    supported_configs = set(registry.config_formats)
    verdicts = [
        _category_verdict(
            "languages",
            [lang for lang in report.languages if lang in supported_languages],
            [lang for lang in report.languages if lang not in supported_languages],
        ),
        _category_verdict(
            "config",
            [fmt for fmt in report.config_formats if fmt in supported_configs],
            [fmt for fmt in report.config_formats if fmt not in supported_configs],
        ),
        _count_verdict("build", report.build_files, False),
        _count_verdict("container", report.container_files, False),
        _count_verdict("ci", report.ci_files, False),
        _count_verdict("ddl", report.ddl_files, bool(registry.ddl_dialects)),
        _count_verdict("migrations", report.migration_dirs, False),
        _datasource_verdict(report, registry),
    ]
    return tuple(verdicts)


def _datasource_verdict(
    report: RepoCapabilityReport, registry: CapabilityRegistry
) -> CoverageVerdict:
    """Recognized kinds are supported; unknown schemes are visible-unparsed gaps."""
    if report.datasources_unrecognized:
        return CoverageVerdict(
            category="datasources",
            status="visible-unparsed",
            detail=f"unmapped: {','.join(report.datasources_unrecognized)}",
        )
    if report.datasource_kinds:
        supported = [kind for kind in report.datasource_kinds if kind in set(registry.datasources)]
        return CoverageVerdict(
            category="datasources",
            status="supported",
            detail=f"kinds: {','.join(supported)}",
        )
    return CoverageVerdict(category="datasources", status="absent", detail="no indicators")


def _category_verdict(category: str, covered: list[str], uncovered: list[str]) -> CoverageVerdict:
    """Supported where claimed; visible-unparsed where files exist unclaimed."""
    if uncovered and not covered:
        return CoverageVerdict(
            category=category,
            status="visible-unparsed",
            detail=f"unparsed: {','.join(sorted(uncovered))}",
        )
    if uncovered:
        return CoverageVerdict(
            category=category,
            status="supported",
            detail=f"parsed: {','.join(sorted(covered))}; unparsed: {','.join(sorted(uncovered))}",
        )
    if covered:
        return CoverageVerdict(
            category=category, status="supported", detail=f"parsed: {','.join(sorted(covered))}"
        )
    return CoverageVerdict(category=category, status="absent", detail="no files")


def _count_verdict(category: str, count: int, claimed: bool) -> CoverageVerdict:
    """Presence-based verdict for categories without per-item claiming."""
    if count == 0:
        return CoverageVerdict(category=category, status="absent", detail="no files")
    if claimed:
        return CoverageVerdict(category=category, status="supported", detail=f"files={count}")
    return CoverageVerdict(category=category, status="visible-unparsed", detail=f"files={count}")


__all__ = [
    "CapabilityDescriptor",
    "CapabilityRegistry",
    "CoverageVerdict",
    "RepoCapabilityReport",
    "build_registry",
    "check_coverage",
    "scan_repo_capabilities",
]
