"""C05 route signals: manifests and served paths prove a service."""

from __future__ import annotations

from inquest.code_intel.route_signals import has_route_signal


def _write(root, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def test_cf_health_endpoint_is_a_signal(tmp_path) -> None:
    """A manifest HTTP endpoint promotes without any source scan."""
    _write(
        tmp_path,
        "manifest.yml",
        "applications:\n- name: shop\n  health-check-type: http\n"
        "  health-check-http-endpoint: /health\n",
    )
    assert has_route_signal(tmp_path) is True


def test_java_controller_is_a_signal(tmp_path) -> None:
    """A mapped Spring controller exposes routes."""
    _write(
        tmp_path,
        "ShopController.java",
        '@RestController\n@RequestMapping("/v1/orders")\npublic class ShopController {\n'
        '  @GetMapping("/{id}")\n  public String get() { return "ok"; }\n}\n',
    )
    assert has_route_signal(tmp_path) is True


def test_plain_library_has_no_signal(tmp_path) -> None:
    """A POJO plus a pom is a library: names without routes."""
    _write(tmp_path, "pom.xml", "<project><artifactId>ledger</artifactId></project>")
    _write(tmp_path, "Ledger.java", "public class Ledger {\n  public int sum() { return 1; }\n}\n")
    assert has_route_signal(tmp_path) is False


def test_empty_checkout_has_no_signal(tmp_path) -> None:
    """Nothing checked out means nothing served."""
    assert has_route_signal(tmp_path) is False
