"""C05 Spring config discovery plus profile-aware merging."""

from __future__ import annotations

from inquest.code_intel.spring.combine import combine_configs, config_value
from inquest.code_intel.spring.files import find_spring_configs


def _write(root, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def test_finds_base_and_profile_variants(tmp_path) -> None:
    """application/bootstrap files found anywhere; profile from filename."""
    (tmp_path / "config").mkdir()
    _write(tmp_path, "application.properties", "spring.application.name=shop\n")
    _write(tmp_path / "config", "application-prod.yml", "server:\n  port: 8081\n")
    _write(tmp_path, "bootstrap.yaml", "spring:\n  cloud:\n    config:\n      uri: x\n")
    _write(tmp_path, "README.md", "# nope\n")
    documents = {doc.path: doc.profile for doc in find_spring_configs(tmp_path)}
    assert documents == {
        "application.properties": "",
        "config/application-prod.yml": "prod",
        "bootstrap.yaml": "",
    }


def test_profile_suffix_after_first_dash(tmp_path) -> None:
    """application-my-prod selects profile my-prod, matched exactly."""
    _write(tmp_path, "application-my-prod.properties", "a=b\n")
    (document,) = find_spring_configs(tmp_path)
    assert document.profile == "my-prod"


def test_combine_profile_overrides_base(tmp_path) -> None:
    """Active profile values win; inactive profiles are ignored."""
    _write(tmp_path, "application.properties", "name=base\nport=8080\n")
    _write(tmp_path, "application-prod.properties", "port=8081\n")
    _write(tmp_path, "application-dev.properties", "port=9000\n")
    documents = find_spring_configs(tmp_path)
    merged = combine_configs(documents, ("prod",))
    assert config_value(merged, "port") == "8081"
    assert config_value(merged, "name") == "base"
    by_key = {entry.key: entry for entry in merged}
    assert by_key["port"].profile == "prod"
    assert by_key["port"].source_path == "application-prod.properties"


def test_combine_without_profiles_uses_base_only(tmp_path) -> None:
    """No active profiles means profile files never apply."""
    _write(tmp_path, "application.properties", "port=8080\n")
    _write(tmp_path, "application-prod.properties", "port=8081\n")
    merged = combine_configs(find_spring_configs(tmp_path))
    assert config_value(merged, "port") == "8080"


def test_combine_remote_outranks_local(tmp_path) -> None:
    """Config-server overlay wins and carries remote provenance."""
    _write(tmp_path, "application.properties", "port=8080\n")
    merged = combine_configs(
        find_spring_configs(tmp_path),
        ("prod",),
        {"port": "9090"},
        remote_source="config-server:shop/prod",
    )
    assert config_value(merged, "port") == "9090"
    (entry,) = [entry for entry in merged if entry.key == "port"]
    assert entry.source_path == "config-server:shop/prod"
    assert entry.profile == "prod"


def test_combine_missing_key_reads_empty() -> None:
    """Absent keys read empty, never raise."""
    assert config_value((), "spring.application.name") == ""


def test_oversized_configs_skipped(tmp_path) -> None:
    """Files over the read cap are skipped, never truncated."""
    big = tmp_path / "application.properties"
    big.write_bytes(b"x=y\n" * 40000)
    assert find_spring_configs(tmp_path) == ()
