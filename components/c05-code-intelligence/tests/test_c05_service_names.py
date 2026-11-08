"""Service-name extraction. Manifests propose, nothing is guessed."""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel.service_names import extract_service_names


def _write(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def test_spring_name_wins_from_properties(tmp_path: Path) -> None:
    """spring.application.name beats the directory fallback."""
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


def test_no_manifests_falls_back_to_directory(tmp_path: Path) -> None:
    """No manifests means the checkout slug proposes, labeled as fallback."""
    _write(tmp_path, "README.md", "# nothing here\n")
    (proposal,) = extract_service_names(tmp_path)
    assert proposal.name == tmp_path.name
    assert proposal.source == "checkout directory name"
