"""Config resource tests: properties, YAML, merge, redaction. Synthetic fixtures only."""

from __future__ import annotations

from inquest.code_intel.resources import (
    CodeConfigDocument,
    merge_configs,
    parse_properties,
    parse_yaml,
    redact_value,
    resolve_placeholder,
)


def test_properties_last_wins_with_lines() -> None:
    """Later duplicate keys win; comments and blanks are ignored."""
    pairs = parse_properties("# top\n\na=1\na=2\n! bang\nb: x\n")
    assert pairs == [("a", "1", 3), ("a", "2", 4), ("b", "x", 6)]


def test_yaml_flattens_maps_and_lists() -> None:
    """Nested maps dot-join; lists index numerically; nulls drop."""
    text = "server:\n  ports: [8080, 8081]\n  host: example\nempty:\n"
    assert parse_yaml(text) == [
        ("server.ports[0]", 8080),
        ("server.ports[1]", 8081),
        ("server.host", "example"),
    ]


def test_yaml_unparseable_returns_empty() -> None:
    """Broken YAML degrades to empty, never raises."""
    assert parse_yaml(":\t:\n  - [unclosed") == []


def test_merge_applies_precedence_and_redacts() -> None:
    """Later documents win per key; secret-shaped values mask."""
    base = CodeConfigDocument(path="application.properties", text="endpoint=https://a\nother=1\n")
    profile = CodeConfigDocument(
        path="application-prod.properties", text="endpoint=https://b\n", profile="prod"
    )
    secrets = CodeConfigDocument(path="s.properties", text="client.secret=hunter2\n")
    merged = {entry.key: entry for entry in merge_configs((base, profile, secrets))}
    assert merged["endpoint"].value == "https://b"
    assert merged["endpoint"].profile == "prod"
    assert merged["other"].source_path == "application.properties"
    assert merged["client.secret"].value == "***"


def test_order_configs_puts_base_first() -> None:
    """Alphabetical read order would clobber profiles; explicit order fixes it."""
    from inquest.code_intel.resources import order_configs

    docs = (
        CodeConfigDocument(path="application-prod.properties", text="a=2\n", profile="prod"),
        CodeConfigDocument(path="application.properties", text="a=1\n"),
    )
    ordered = order_configs(docs)
    assert [doc.path for doc in ordered] == [
        "application.properties",
        "application-prod.properties",
    ]
    assert [entry.value for entry in merge_configs(ordered) if entry.key == "a"] == ["2"]


def test_redact_matches_secret_shapes_only() -> None:
    """Token-ish keys mask; ordinary keys pass through."""
    assert redact_value("oauth.token.secret", "x") == "***"
    assert redact_value("password", "x") == "***"
    assert redact_value("endpoint", "https://a") == "https://a"


def test_placeholder_resolves_key_then_default() -> None:
    """Known keys substitute; missing keys fall back to inline defaults."""
    resolved, reason = resolve_placeholder("${host}:${port:8080}", {"host": "h"})
    assert (resolved, reason) == ("h:8080", "")
    resolved, reason = resolve_placeholder("${missing}", {})
    assert (resolved, reason) == ("${missing}", "unresolved:missing")
