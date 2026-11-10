"""Service-name extraction. Manifests propose, nothing is guessed."""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel.service_names import extract_provides, extract_service_names


def _write(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def test_spring_name_wins_from_properties(tmp_path: Path) -> None:
    """spring.application.name proposes with its config source."""
    _write(tmp_path, "application.properties", "spring.application.name=shop\nserver.port=8080\n")
    (proposal,) = extract_service_names(tmp_path)
    assert proposal.name == "shop"
    assert proposal.source == "spring.application.name in application.properties"


def test_maven_artifact_and_npm_name(tmp_path: Path) -> None:
    """pom artifactId and package.json name each propose with evidence."""
    _write(
        tmp_path,
        "pom.xml",
        "<project><modelVersion>4.0.0</modelVersion><artifactId>ledger</artifactId></project>",
    )
    _write(tmp_path, "package.json", '{"name": "storefront"}')
    proposals = {proposal.name: proposal.source for proposal in extract_service_names(tmp_path)}
    assert proposals == {
        "ledger": "artifactId in pom.xml",
        "storefront": "name in package.json",
    }


def test_no_manifests_proposes_nothing(tmp_path: Path) -> None:
    """No manifests means no proposals: the directory slug is never a service."""
    _write(tmp_path, "README.md", "# nothing here\n")
    assert extract_service_names(tmp_path) == ()


def test_synthetic_names_discarded(tmp_path: Path) -> None:
    """Unresolved placeholders and sample values are discarded with reason."""
    _write(
        tmp_path,
        "application.properties",
        "spring.application.name=${service.name}\n",
    )
    assert extract_service_names(tmp_path) == ()
    _write(
        tmp_path,
        "application.properties",
        "spring.application.name=com.example.shop\n",
    )
    assert extract_service_names(tmp_path) == ()


def test_provides_mines_coordinates(tmp_path: Path) -> None:
    """Maven group:artifact, parent fallback, npm name, and Go module path."""
    _write(
        tmp_path,
        "pom.xml",
        "<project><groupId>com.acme</groupId><artifactId>shop</artifactId></project>",
    )
    (proposal,) = extract_provides(tmp_path)
    assert proposal.coordinate == "com.acme:shop"
    assert proposal.source == "coordinates in pom.xml"


def test_provides_falls_back_to_parent_group(tmp_path: Path) -> None:
    """Parent groupId fills in when the project declares none."""
    _write(
        tmp_path,
        "pom.xml",
        "<project><parent><groupId>com.acme</groupId></parent><artifactId>shop</artifactId></project>",
    )
    (proposal,) = extract_provides(tmp_path)
    assert proposal.coordinate == "com.acme:shop"


def test_provides_npm_and_go_modules(tmp_path: Path) -> None:
    """npm name and full Go module path propose with evidence."""
    _write(tmp_path, "package.json", '{"name": "@acme/storefront"}')
    _write(tmp_path, "go.mod", "module github.com/acme/shop\n\ngo 1.21\n")
    proposals = {proposal.coordinate: proposal.source for proposal in extract_provides(tmp_path)}
    assert proposals == {
        "@acme/storefront": "name in package.json",
        "github.com/acme/shop": "module in go.mod",
    }


def test_provides_discards_synthetic_coordinates(tmp_path: Path) -> None:
    """Sample coordinates never become provides."""
    _write(
        tmp_path,
        "pom.xml",
        "<project><groupId>com.example</groupId><artifactId>demo</artifactId></project>",
    )
    assert extract_provides(tmp_path) == ()


def test_gradle_settings_names_service(tmp_path: Path) -> None:
    """rootProject.name proposes with its settings source."""
    _write(tmp_path, "settings.gradle", "rootProject.name = 'shop'\n")
    (proposal,) = extract_service_names(tmp_path)
    assert proposal.name == "shop"
    assert proposal.source == "rootProject.name in settings.gradle"


def test_gradle_build_coordinates_provides(tmp_path: Path) -> None:
    """build.gradle group plus directory artifact coordinate the module."""
    module = tmp_path / "orders"
    module.mkdir()
    (module / "build.gradle").write_text("group = 'com.acme'\n", encoding="utf-8")
    proposals = {p.coordinate: p.source for p in extract_provides(module)}
    assert proposals == {"com.acme:orders": "group in build.gradle"}


def test_gradle_build_prefers_declared_base_name(tmp_path: Path) -> None:
    """archivesBaseName beats the directory name for the artifact."""
    (tmp_path / "build.gradle").write_text(
        "group = 'com.acme'\narchivesBaseName = 'ledger'\n", encoding="utf-8"
    )
    (proposal,) = extract_provides(tmp_path)
    assert proposal.coordinate == "com.acme:ledger"
