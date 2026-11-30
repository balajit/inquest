"""C05 capability tests: derived registry snapshot plus repo-scan goldens."""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel.capabilities import (
    RepoCapabilityReport,
    build_registry,
    check_coverage,
    scan_repo_capabilities,
)


def test_registry_snapshot_pins_today_support() -> None:
    """Golden snapshot: any support change fails loudly with the diff.

    Adding an extractor (or extending one) updates this snapshot in the same
    commit. Nothing here is hand-maintained; the registry is derived.
    """
    registry = build_registry()
    assert registry.modules == (
        "inquest.code_intel.java.boundary",
        "inquest.code_intel.java.branches",
        "inquest.code_intel.java.db_mapping",
        "inquest.code_intel.python.boundary",
        "inquest.code_intel.python.db_mapping",
        "inquest.code_intel.resources",
        "inquest.code_intel.tables",
    )
    assert registry.languages == ("java", "python")
    assert registry.servers == ("aiohttp", "fastapi", "flask", "jax-rs", "spring-mvc", "starlette")
    assert registry.clients == (
        "bean",
        "feign",
        "httpx",
        "microprofile-restclient",
        "requests",
        "rest-template",
        "soap",
    )
    assert registry.config_formats == ("properties", "yaml")
    assert registry.datasources == (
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
    )
    assert registry.ddl_dialects == ("generic-create-table",)
    assert registry.doc_annotations == (
        "microprofile-openapi",
        "springdoc-hidden",
        "springfox",
    )
    assert registry.messaging == ()
    assert registry.kinds == (
        "branch",
        "client",
        "column",
        "condition",
        "config-binding",
        "config-key",
        "datasource",
        "embeddable",
        "engine-url",
        "entity-column",
        "entity-id",
        "entity-table",
        "foreign-key",
        "inheritance",
        "join-column",
        "join-table",
        "manager-query",
        "mapper-statement",
        "migration-table",
        "model-column",
        "model-table",
        "persistence-unit",
        "raw-sql",
        "repository-table",
        "route",
        "secondary-table",
        "server",
        "settings-database",
        "table",
        "template-sql",
    )
    assert len(registry.version) == 16
    assert build_registry().version == registry.version


def test_scan_reports_presence_not_understanding(tmp_path: Path) -> None:
    """The probe classifies files; framework names never appear in its output."""
    root = tmp_path / "shop"
    (root / "svc").mkdir(parents=True)
    (root / "svc" / "Main.java").write_text("class Main {}")
    (root / "svc" / "api.py").write_text("x = 1")
    (root / "svc" / "app.properties").write_text("a=1")
    (root / "svc" / "schema.sql").write_text("CREATE TABLE t (id INT)")
    (root / "pom.xml").write_text("<project/>")
    (root / "Dockerfile").write_text("FROM x")
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "ci.yml").write_text("jobs: {}")
    (root / "flyway" / "migrations").mkdir(parents=True)
    (root / "flyway" / "migrations" / "V1__init.sql").write_text("CREATE TABLE m (id INT)")
    (root / "notes.txt").write_text("uninteresting")

    report = scan_repo_capabilities(root)
    assert report.languages == ("java", "python")
    # ci.yml counts as CI, not yaml: one file, one category, CI check wins.
    assert report.config_formats == ("properties",)
    assert report.build_files == 1
    assert report.container_files == 1
    assert report.ci_files == 1
    # The flyway SQL counts as migration, not ddl: one file, one category.
    assert report.ddl_files == 1
    assert report.migration_dirs == 1
    assert report.files_seen == 8
    assert report.files_skipped == 1
    assert not report.truncated
    assert len(report.tree_digest) == 16


def test_scan_finds_spring_jndi_lookups(tmp_path: Path) -> None:
    """jee:jndi-lookup names and spring jndi keys surface as JNDI names."""
    root = tmp_path / "shop"
    (root / "META-INF").mkdir(parents=True)
    (root / "META-INF" / "resources.xml").write_text(
        "<beans>"
        '<jee:jndi-lookup id="shop.DataSource" jndi-name="acme.corp.jdbc.ShoppingDataSource"/>\n'
        '<jee:jndi-lookup id="shop.Cache" jndi-name="acme.corp.jdbc.CacheDataSource"/>'
        "</beans>\n"
    )
    (root / "application.properties").write_text(
        "spring.datasource.jndi-name=acme.corp.jdbc.LegacyDataSource\n"
    )
    report = scan_repo_capabilities(root)
    assert report.jndi_datasources == (
        "acme.corp.jdbc.CacheDataSource",
        "acme.corp.jdbc.LegacyDataSource",
        "acme.corp.jdbc.ShoppingDataSource",
    )
    assert report.datasource_kinds == ()


def test_scan_is_deterministic_and_bounded(tmp_path: Path) -> None:
    """Same tree scans byte-equal; oversized trees truncate with counts."""
    root = tmp_path / "big"
    root.mkdir()
    for index in range(12):
        (root / f"m{index}.py").write_text("x = 1")
    first = scan_repo_capabilities(root)
    second = scan_repo_capabilities(root)
    assert first == second
    capped = scan_repo_capabilities(root, max_files=5)
    assert capped.truncated is True
    assert capped.files_seen == 5


def test_coverage_verdicts_name_gaps_not_frameworks() -> None:
    """Supported where claimed; visible-unparsed with counts otherwise."""
    registry = build_registry()
    probed = RepoCapabilityReport(
        repo_root="shop",
        tree_digest="abc123",
        files_seen=9,
        languages=("python", "go"),
        config_formats=("properties", "toml"),
        build_files=2,
        container_files=1,
        ci_files=0,
        ddl_files=1,
        migration_dirs=1,
    )
    verdicts = {item.category: item for item in check_coverage(probed, registry)}
    assert verdicts["languages"].status == "supported"
    assert "go" in verdicts["languages"].detail
    assert verdicts["config"].status == "supported"
    assert "toml" in verdicts["config"].detail
    assert verdicts["build"].status == "visible-unparsed"
    assert verdicts["container"].status == "visible-unparsed"
    assert verdicts["ci"].status == "absent"
    assert verdicts["ddl"].status == "supported"
    assert verdicts["migrations"].status == "visible-unparsed"
    assert verdicts["datasources"].status == "absent"


def _pairs(text: str) -> list[tuple[str, str]]:
    from inquest.code_intel.resources import parse_properties

    return [(key, value) for key, value, _ in parse_properties(text)]


def test_detect_datasources_covers_ten_kinds() -> None:
    """Every table row fires on its canonical signal; signals stay minimal."""
    from inquest.code_intel.resources import detect_datasources

    found, unknown = detect_datasources(
        _pairs(
            "spring.datasource.url=jdbc:postgresql://db:5432/shop\n"
            "legacy.url=jdbc:oracle:thin:@db:1521/xe\n"
            "warehouse.url=jdbc:mysql://db:3306/w\n"
            "mssql.url=jdbc:sqlserver://db:1433;database=m\n"
            "mongo.uri=mongodb://db:27017/app\n"
            "couch.uri=couchbase://db/bucket\n"
            "cache.url=redis://db:6379/0\n"
        )
        + [
            ("app.dynamodb.table", "orders"),
            ("app.cassandra.contact-points", "db1"),
            ("app.elasticsearch.hosts", "db:9200"),
            ("spring.datasource.driver-class-name", "org.postgresql.Driver"),
            ("django.engine", "django.db.backends.mysql"),
        ]
    )
    kinds = {finding.kind for finding in found}
    assert kinds == {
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
    }
    assert unknown == ()
    by_kind = {finding.kind: finding for finding in found}
    assert by_kind["postgresql"].signal == "url"
    assert by_kind["oracle"].signal == "url"
    assert by_kind["cassandra"].signal == "key"
    assert by_kind["dynamodb"].signal == "key"


def test_detect_datasources_resolves_placeholders_and_ignores_noise() -> None:
    """${..:default} defaults are honored; random URLs stay out of the report."""
    from inquest.code_intel.resources import detect_datasources

    found, unknown = detect_datasources(
        [
            ("spring.datasource.url", "${DB_URL:jdbc:postgresql://db:5432/shop}"),
            ("spring.datasource.url", "${DB_URL}"),
            ("homepage", "https://example.com/docs"),
            ("plain", "just words"),
        ]
    )
    assert [(finding.kind, finding.signal) for finding in found] == [("postgresql", "url")]
    assert unknown == ()


def test_detect_datasources_unknown_schemes_need_datasource_keys() -> None:
    """Novel schemes surface only on datasource-shaped keys, never anywhere."""
    from inquest.code_intel.resources import detect_datasources

    _, unknown = detect_datasources([("acme.datasource.url", "jdbc:cache://db/ns")])
    assert unknown == ("jdbc:cache:",)
    _, quiet = detect_datasources([("homepage", "https://example.com/docs")])
    assert quiet == ()


def test_detect_datasources_never_emits_values() -> None:
    """Findings carry kinds and keys; connection text never leaves detection."""
    from inquest.code_intel.resources import detect_datasources

    found, _ = detect_datasources(
        [("spring.datasource.url", "jdbc:postgresql://admin:s3cret@db:5432/shop")]
    )
    assert len(found) == 1
    assert "s3cret" not in repr(found) and "admin" not in repr(found)
    redacted, _ = detect_datasources([("spring.datasource.url", "***")])
    assert redacted == ()


def test_scan_detects_datasources_from_config(tmp_path: Path) -> None:
    """End to end: config files in the tree become kinds on the report."""
    root = tmp_path / "shop"
    (root / "svc").mkdir(parents=True)
    (root / "svc" / "Main.java").write_text("class Main {}")
    (root / "svc" / "application.properties").write_text(
        "spring.datasource.url=jdbc:postgresql://db:5432/shop\n"
    )
    (root / "svc" / "application-cache.yaml").write_text("cache:\n  url: redis://db:6379/0\n")
    report = scan_repo_capabilities(root)
    assert report.datasource_kinds == ("postgresql", "redis")
    assert report.datasources_unrecognized == ()
    verdicts = {item.category: item for item in check_coverage(report, build_registry())}
    assert verdicts["datasources"].status == "supported"


def test_scan_marks_unknown_schemes(tmp_path: Path) -> None:
    """Novel schemes surface as visible-unparsed gaps, not silent misses."""
    root = tmp_path / "shop"
    (root / "svc").mkdir(parents=True)
    (root / "svc" / "application.properties").write_text("acme.datasource.url=jdbc:cache://x\n")
    report = scan_repo_capabilities(root)
    assert report.datasource_kinds == ()
    assert report.datasources_unrecognized == ("jdbc:cache:",)
    verdicts = {item.category: item for item in check_coverage(report, build_registry())}
    assert verdicts["datasources"].status == "visible-unparsed"
