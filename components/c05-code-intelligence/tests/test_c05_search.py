"""Search unit tests: tokenizer, BM25, ranking, and the port end to end."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from inquest.code_intel import (
    CodeSearchDocument,
    CodeSearchPort,
    CodeSearchRequest,
    CodeSearchResult,
    CodeSymbol,
    RevisionScope,
    build_code_intelligence_services,
    parse_source,
    query_terms,
    search_documents,
    split_identifiers,
)
from inquest.code_intel.bm25 import score_documents
from inquest.code_intel.ranking import HitSignal, assign_tier, rank_hits

_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05"


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="fixture-repo", revision="abc123")


def test_split_identifiers_splits_snake_and_camel() -> None:
    """One chunk emits itself plus snake and camel parts, lowercased."""
    assert split_identifiers("TemplateKey") == ["templatekey", "template", "key"]
    assert split_identifiers("template_key") == ["template_key", "template", "key"]
    assert split_identifiers("OrderServiceHandler") == [
        "orderservicehandler",
        "order",
        "service",
        "handler",
    ]


def test_split_identifiers_dedupes_and_drops_single_letters() -> None:
    """Repeats collapse; loop variables vanish; digits stay."""
    assert split_identifiers("x = key + key") == ["key"]
    assert split_identifiers("v2") == ["v2"]


def test_query_terms_drops_stopwords() -> None:
    """Interrogatives never reach BM25; code terms survive."""
    assert query_terms("which validator rejects this") == ["validator", "rejects"]
    assert query_terms("what is the") == []


def test_bm25_orders_by_overlap_and_drops_zeros() -> None:
    """Higher term frequency wins; scoreless documents never surface."""
    scores = score_documents(
        [["cat"], ["cat", "cat", "cat"], ["dog"]],
        ["cat"],
    )
    assert scores[1] > scores[0] > 0
    assert scores[2] == 0.0


def test_bm25_empty_inputs_score_zero() -> None:
    """Empty corpus or empty terms mean absence, never an error."""
    assert score_documents([], ["cat"]) == []
    assert score_documents([["cat"]], []) == [0.0]


def test_bm25_is_deterministic() -> None:
    """Same inputs score identically every time."""
    docs = [["checkout", "sku"], ["sku"], ["checkout", "checkout", "sku", "quantity"]]
    assert score_documents(docs, ["checkout", "sku"]) == score_documents(docs, ["checkout", "sku"])


def test_assign_tier_exact_filename_beats_path_mention() -> None:
    """Lead term equal to the stem is tier 0; a shared path token is tier 1."""
    exact = HitSignal(
        rel="shop/validator.py",
        stem="validator",
        name="validator.py",
        match_line="x = 1",
        terms=("validator", "rejects"),
    )
    partial = HitSignal(
        rel="shop/order_validator.py",
        stem="order_validator",
        name="order_validator.py",
        match_line="x = 1",
        terms=("validator", "rejects"),
    )
    assert assign_tier(exact) == 0
    assert assign_tier(partial) == 1


def test_rank_hits_tier_then_score_then_path() -> None:
    """Coarse tier first, BM25 within a tier, path as the final tiebreak."""
    signals = [
        HitSignal(rel="b.py", stem="b", name="b.py", match_line="hit", bm25_score=9.0),
        HitSignal(
            rel="a.py",
            stem="a",
            name="a.py",
            match_line="def hit():",
            terms=("hit",),
            bm25_score=1.0,
        ),
        HitSignal(rel="c.py", stem="c", name="c.py", match_line="hit", bm25_score=9.0),
    ]
    assert rank_hits(signals) == [1, 0, 2]


def test_rank_hits_floor_and_limit() -> None:
    """Weak tails drop below the floor; the limit caps the head."""
    signals = [
        HitSignal(rel=f"{i}.py", stem=f"{i}", name=f"{i}.py", match_line="x", bm25_score=float(i))
        for i in (10, 5, 1)
    ]
    assert rank_hits(signals, min_score_fraction=0.6) == [0]
    assert rank_hits(signals, limit=2) == [0, 1]
    assert rank_hits([]) == []


def _project_corpus(project: str, suffix: str) -> tuple[list[CodeSearchDocument], list[CodeSymbol]]:
    """Parse a fixture project into documents plus symbols."""
    root = _FIXTURES / project
    documents: list[CodeSearchDocument] = []
    symbols: list[CodeSymbol] = []
    for file in sorted(root.rglob(f"*{suffix}")):
        rel = file.relative_to(root).as_posix()
        text = file.read_text(encoding="utf-8")
        documents.append(CodeSearchDocument(path=rel, text=text))
        symbols.extend(parse_source(_scope(), rel, text).symbols)
    return documents, symbols


def test_search_python_project_definition_outranks_body() -> None:
    """The defining file wins over a higher-BM25 caller; refs attach."""
    documents, symbols = _project_corpus("sample-python", ".py")
    result = search_documents(documents, symbols, "checkout quantity sku")
    assert isinstance(result, CodeSearchResult)
    assert result.query_terms == ["checkout", "quantity", "sku"]
    top, second = result.hits[0], result.hits[1]
    assert (top.path, top.node_kind) == ("shop/service.py", "def")
    assert top.symbol_ref is not None
    assert top.symbol_ref.qualified_name == "shop.service.checkout"
    assert second.path == "shop/cli.py"
    assert result.hits == search_documents(documents, symbols, "checkout quantity sku").hits


def test_search_python_project_second_query() -> None:
    """A status question lands on the model holding the enum."""
    documents, symbols = _project_corpus("sample-python", ".py")
    result = search_documents(documents, symbols, "buyable stock status")
    assert result.hits[0].path == "shop/models.py"
    assert result.hits[0].symbol_ref is not None
    assert result.hits[0].symbol_ref.qualified_name == "shop.models.ProductStatus.is_buyable"


def test_search_java_project_interface_and_pricing() -> None:
    """Interface file answers the repository question; pricing answers tax."""
    documents, symbols = _project_corpus("sample-java", ".java")
    first = search_documents(documents, symbols, "repositories find product sku")
    assert first.hits[0].path == "com/example/shop/store/ProductRepository.java"
    assert first.hits[0].symbol_ref is not None
    assert (
        first.hits[0].symbol_ref.qualified_name == "com.example.shop.store.ProductRepository#find"
    )
    second = search_documents(documents, symbols, "tax rate pricing")
    assert second.hits[0].path == "com/example/shop/service/PricingService.java"
    assert second.hits[0].symbol_ref is not None
    assert (
        second.hits[0].symbol_ref.qualified_name
        == "com.example.shop.service.PricingService#PricingService"
    )


def test_search_empty_query_matches_nothing() -> None:
    """Stopword-only queries and empty corpora yield no hits."""
    documents, symbols = _project_corpus("sample-python", ".py")
    assert search_documents(documents, symbols, "what is the").hits == []
    assert search_documents([], [], "checkout").hits == []


def test_search_floor_applies_to_raw_scores() -> None:
    """The floor compares BM25 maxima, so a tier winner can still drop."""
    documents, symbols = _project_corpus("sample-python", ".py")
    result = search_documents(documents, symbols, "checkout quantity sku", min_score_fraction=0.9)
    assert [hit.path for hit in result.hits] == ["shop/cli.py"]


def test_search_limit_and_request_validation() -> None:
    """Limits cap after ranking; requests reject a zero limit."""
    documents, symbols = _project_corpus("sample-python", ".py")
    result = search_documents(documents, symbols, "checkout quantity sku", limit=1)
    assert [hit.path for hit in result.hits] == ["shop/service.py"]
    with pytest.raises(ValidationError):
        CodeSearchRequest(
            scope=_scope(),
            query="checkout",
            documents=[CodeSearchDocument(path="a.py", text="checkout")],
            limit=0,
        )


def test_service_implements_port_and_attaches_refs() -> None:
    """The builder service satisfies the port; refs need parsed symbols."""
    documents, symbols = _project_corpus("sample-python", ".py")
    service, _, _, _, _, _ = build_code_intelligence_services()
    assert isinstance(service, CodeSearchPort)
    request = CodeSearchRequest(scope=_scope(), query="checkout quantity sku", documents=documents)
    assert service.search(request).hits[0].symbol_ref is None
    with_symbols = CodeSearchRequest(
        scope=_scope(),
        query="checkout quantity sku",
        documents=documents,
        symbols=symbols,
    )
    assert service.search(with_symbols).hits[0].symbol_ref is not None
