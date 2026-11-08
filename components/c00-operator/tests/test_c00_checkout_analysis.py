"""C00 checkout analysis: mined services, datasources, owns, fallbacks."""

from __future__ import annotations

from pathlib import Path

from inquest.code_intel.checkout_analysis import (
    analyze_checkout,
    collect_xml_documents,
)
from inquest.runtime.checkout import read_checkout

_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05"


def test_analyze_missing_checkout_falls_back() -> None:
    """Doubles and odd trees mine nothing; fallbacks keep the contract."""
    analysis = analyze_checkout(Path("/nonexistent-checkout"), "acme/shop", [], [])
    assert analysis.services, "miner or slug fallback keeps services non-empty"
    assert analysis.datasources == ("acme/shop",)
    assert analysis.owns == ()
    assert analysis.languages == ()


def test_analyze_sample_python_mines_services() -> None:
    """Real checkouts mine real names; fallbacks never appear alongside."""
    dest = _FIXTURES / "sample-python"
    corpus = read_checkout(dest)
    analysis = analyze_checkout(dest, "acme/shop", list(corpus.facts_docs), [])
    assert analysis.services, "sample-python must mine at least one service"
    assert analysis.datasources, "datasource fallback keeps the contract"
    assert isinstance(analysis.owns, tuple)
    assert analysis.languages, "python suffix must classify a language"


def test_collect_xml_documents_bounds_reads(tmp_path: Path) -> None:
    """Counted reads only; oversized files are skipped, never truncated."""
    for index in range(40):
        (tmp_path / f"mapper-{index:02d}.xml").write_text("<mapper/>")
    big = tmp_path / "big.xml"
    big.write_text("x" * 70000)
    documents = collect_xml_documents(tmp_path)
    assert len(documents) <= 32
    assert all(len(doc.text) <= 65536 for doc in documents)
    assert "big.xml" not in [Path(doc.path).name for doc in documents]
    assert collect_xml_documents(tmp_path / "missing") == []


def _java_entity(dest: Path) -> None:
    (dest / "Order.java").write_text(
        "@Entity\n@Table(name = \"orders\")\npublic class Order {\n}\n"
    )


def _spring_jndi(dest: Path, *names: str) -> None:
    lookups = "".join(
        f'<jee:jndi-lookup id="ds{index}" jndi-name="{name}" />'
        for index, name in enumerate(names)
    )
    (dest / "datasource.xml").write_text(f"<beans>{lookups}</beans>")


def test_analyze_claims_matched_datasource_with_scope(tmp_path: Path) -> None:
    """Known JNDI ids claim owned tables intersected with the approved scope."""
    _java_entity(tmp_path)
    _spring_jndi(tmp_path, "java:comp/env/jdbc/BillingDB")
    corpus = read_checkout(tmp_path)
    analysis = analyze_checkout(
        tmp_path,
        "acme/shop",
        list(corpus.facts_docs),
        collect_xml_documents(tmp_path),
        {"java:comp/env/jdbc/billingdb": ["orders", "private"]},
    )
    assert analysis.datasource_claims == {"java:comp/env/jdbc/billingdb": ["orders"]}


def test_analyze_claims_unknown_datasource_without_schemas(tmp_path: Path) -> None:
    """Unmatched ids claim the id alone; the error forces the author's decision."""
    _java_entity(tmp_path)
    _spring_jndi(tmp_path, "java:comp/env/jdbc/MysteryDB")
    corpus = read_checkout(tmp_path)
    analysis = analyze_checkout(
        tmp_path, "acme/shop", list(corpus.facts_docs), collect_xml_documents(tmp_path), {}
    )
    assert analysis.datasource_claims == {"java:comp/env/jdbc/MysteryDB": []}


def test_analyze_claims_nothing_without_names(tmp_path: Path) -> None:
    """No JNDI names anywhere means no datasource claims at all."""
    _java_entity(tmp_path)
    corpus = read_checkout(tmp_path)
    analysis = analyze_checkout(
        tmp_path,
        "acme/shop",
        list(corpus.facts_docs),
        [],
        {"billing": ["orders"]},
    )
    assert analysis.datasource_claims == {}
