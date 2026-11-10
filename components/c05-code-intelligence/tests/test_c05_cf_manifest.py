"""C05 Cloud Foundry manifests: app identity, routes, bound services."""

from __future__ import annotations

from inquest.code_intel.cloud.cf import parse_cf_manifest_text, parse_cf_manifests


def test_multi_app_manifest(tmp_path) -> None:
    """Names, endpoints, bound instances, and paths each land with evidence."""
    (tmp_path / "manifest.yml").write_text(
        "applications:\n"
        "- name: shop\n"
        "  path: service/\n"
        "  health-check-type: http\n"
        "  health-check-http-endpoint: /health\n"
        "  services: [billing-db, config-server]\n"
        "- name: worker\n"
        "  health-check-type: process\n",
        encoding="utf-8",
    )
    (manifest,) = parse_cf_manifests(tmp_path)
    assert manifest.source_path == "manifest.yml"
    shop, worker = manifest.applications
    assert shop.name == "shop"
    assert shop.path == "service/"
    assert shop.health_check_endpoint == "/health"
    assert shop.services == ("billing-db", "config-server")
    assert worker.name == "worker"
    assert worker.health_check_endpoint == ""
    assert worker.services == ()


def test_blank_names_skipped() -> None:
    """Entries without names never become applications."""
    manifest = parse_cf_manifest_text(
        "applications:\n- path: service/\n- name: '  '\n- name: ok\n", "manifest.yml"
    )
    assert [app.name for app in manifest.applications] == ["ok"]


def test_invalid_yaml_reads_empty() -> None:
    """Unparseable manifests read as no applications, never raise."""
    assert parse_cf_manifest_text("applications: [unclosed", "manifest.yml").applications == ()


def test_oversized_manifests_skipped(tmp_path) -> None:
    """Files over the read cap are skipped, never truncated."""
    big = tmp_path / "manifest.yml"
    big.write_bytes(b"applications:\n- name: shop\n" + b"x" * 200000)
    assert parse_cf_manifests(tmp_path) == ()
