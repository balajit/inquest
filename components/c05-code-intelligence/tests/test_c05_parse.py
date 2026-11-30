"""Parse unit tests: tree-sitter parsing, symbol extraction, golden fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from inquest.code_intel import (
    CodeIntelligenceConfig,
    ParseOutcome,
    RevisionScope,
    SymbolKind,
    parse_source,
)
from inquest.code_intel.grammars import UnsupportedLanguageError
from inquest.code_intel.parse import OversizedSource

_FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "c05"
_PY_PROJECT = _FIXTURES / "sample-python"
_JAVA_PROJECT = _FIXTURES / "sample-java"


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="fixture-repo", revision="abc123")


def _text(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


def test_python_fixture_symbols() -> None:
    """Golden Python symbols: qualified names, kinds, and key spans."""
    outcome = parse_source(_scope(), "sample.py", _text("sample.py"))
    assert outcome.has_errors is False
    assert outcome.skipped_error_nodes == 0
    got = [(s.ref.qualified_name, s.kind) for s in outcome.symbols]
    assert got == [
        ("sample.import os", SymbolKind.IMPORT),
        ("sample.from helpers import connect as db_connect", SymbolKind.IMPORT),
        ("sample.Repository", SymbolKind.CLASS),
        ("sample.Repository.__init__", SymbolKind.METHOD),
        ("sample.Repository.find_user", SymbolKind.METHOD),
        ("sample.Repository.version", SymbolKind.METHOD),
        ("sample.search", SymbolKind.FUNCTION),
        ("sample.main", SymbolKind.FUNCTION),
    ]
    by_name = {s.ref.qualified_name: s for s in outcome.symbols}
    assert (by_name["sample.Repository"].start_line, by_name["sample.Repository"].end_line) == (
        9,
        25,
    )
    assert (
        by_name["sample.Repository.version"].start_line,
        by_name["sample.Repository.version"].end_line,
    ) == (
        23,
        25,
    )
    assert by_name["sample.import os"].ref.path == "sample.py"
    assert all(s.path == "sample.py" for s in outcome.symbols)


def test_symbol_identity_includes_path_and_kind() -> None:
    """A body edit does not alter identity; a path move does."""
    first = parse_source(_scope(), "one.py", "def run():\n    return 1\n").symbols[0].ref
    edited = parse_source(_scope(), "one.py", "def run():\n    return 2\n").symbols[0].ref
    moved = parse_source(_scope(), "two.py", "def run():\n    return 2\n").symbols[0].ref
    assert first == edited
    assert first != moved


def test_java_fixture_symbols() -> None:
    """Golden Java symbols: nested types, members, imports, interface."""
    outcome = parse_source(_scope(), "Sample.java", _text("Sample.java"))
    assert outcome.has_errors is False
    assert outcome.skipped_error_nodes == 0
    got = [(s.ref.qualified_name, s.kind) for s in outcome.symbols]
    assert got == [
        ("com.example.import java.util.List;", SymbolKind.IMPORT),
        ("com.example.import java.util.ArrayList;", SymbolKind.IMPORT),
        ("com.example.Sample", SymbolKind.CLASS),
        ("com.example.Sample#dsn", SymbolKind.FIELD),
        ("com.example.Sample#VERSION", SymbolKind.FIELD),
        ("com.example.Sample#Sample", SymbolKind.METHOD),
        ("com.example.Sample#findUser", SymbolKind.METHOD),
        ("com.example.Sample.Cache", SymbolKind.CLASS),
        ("com.example.Sample.Cache#hits", SymbolKind.FIELD),
        ("com.example.Sample.Cache#record", SymbolKind.METHOD),
        ("com.example.Sample.Loader", SymbolKind.INTERFACE),
        ("com.example.Sample.Loader#load", SymbolKind.METHOD),
        ("com.example.Sample#all", SymbolKind.METHOD),
    ]
    by_name = {s.ref.qualified_name: s for s in outcome.symbols}
    assert (
        by_name["com.example.Sample#findUser"].start_line,
        by_name["com.example.Sample#findUser"].end_line,
    ) == (
        14,
        19,
    )
    assert all(s.path == "Sample.java" for s in outcome.symbols)


def test_parse_is_deterministic() -> None:
    """Same bytes twice give equal outcomes."""
    first = parse_source(_scope(), "sample.py", _text("sample.py"))
    second = parse_source(_scope(), "sample.py", _text("sample.py"))
    assert first == second
    assert isinstance(first, ParseOutcome)


def test_error_recovery_keeps_clean_symbols() -> None:
    """Broken declarations drop and count as skipped; clean ones survive."""
    source = "def broken(:\n\n\ndef ok():\n    return 1\n"
    outcome = parse_source(_scope(), "sample.py", source)
    assert outcome.has_errors is True
    qualified = [s.ref.qualified_name for s in outcome.symbols]
    assert "sample.ok" in qualified
    assert not any("broken" in name for name in qualified)


def test_unsupported_suffix_raises() -> None:
    """Unknown suffixes route elsewhere, never misparse."""
    with pytest.raises(UnsupportedLanguageError):
        parse_source(_scope(), "notes.txt", "hello")


def test_oversized_source_raises() -> None:
    """Files past the byte cap fail closed instead of stalling the loop."""
    config = CodeIntelligenceConfig(max_file_bytes=4)
    with pytest.raises(OversizedSource):
        parse_source(_scope(), "sample.py", _text("sample.py"), config)


def test_depth_cap_hides_nested_symbols() -> None:
    """Depth cap keeps top-level symbols while nested members disappear."""
    config = CodeIntelligenceConfig(max_ast_depth=1)
    outcome = parse_source(_scope(), "sample.py", _text("sample.py"), config)
    qualified = [s.ref.qualified_name for s in outcome.symbols]
    assert "sample.Repository" in qualified
    assert "sample.Repository.find_user" not in qualified


def _sweep(project: Path, suffix: str) -> list[tuple[str, SymbolKind]]:
    """Parse every source file under a fixture project, cleanly."""
    scope = _scope()
    found: list[tuple[str, SymbolKind]] = []
    for file in sorted(project.rglob(f"*{suffix}")):
        outcome = parse_source(scope, file.relative_to(project).as_posix(), file.read_text())
        assert outcome.has_errors is False, file
        assert outcome.skipped_error_nodes == 0, file
        found.extend((s.ref.qualified_name, s.kind) for s in outcome.symbols)
    return found


def test_sample_python_project_sweep() -> None:
    """Every file of the sample Python project parses to its golden symbols."""
    found = _sweep(_PY_PROJECT, ".py")
    assert len(found) == 29
    assert {name for name, _ in found} == {
        "shop.from shop.models import Product, ProductStatus",
        "shop.from shop.service import checkout",
        "shop.from shop.store import ProductStore",
        "shop.cli.import argparse",
        "shop.cli.from shop.service import checkout",
        "shop.cli.from shop.store import ProductStore, load_catalog",
        "shop.cli.main",
        "shop.models.import dataclasses",
        "shop.models.import enum",
        "shop.models.ProductStatus",
        "shop.models.ProductStatus.is_buyable",
        "shop.models.Product",
        "shop.models.Product.total",
        "shop.service.from shop.models import Product",
        "shop.service.from shop.store import ProductStore",
        "shop.service.PricingService",
        "shop.service.PricingService.__init__",
        "shop.service.PricingService.with_tax",
        "shop.service.PricingService.default_rate",
        "shop.service.checkout",
        "shop.store.import json",
        "shop.store.from shop.models import Product, ProductStatus",
        "shop.store.ProductStore",
        "shop.store.ProductStore.__init__",
        "shop.store.ProductStore.save",
        "shop.store.ProductStore.find",
        "shop.store.ProductStore.out_of_stock",
        "shop.store.ProductStore.dump",
        "shop.store.load_catalog",
    }


def test_sample_java_project_sweep() -> None:
    """Every file of the sample Java project parses to its golden symbols."""
    found = _sweep(_JAVA_PROJECT, ".java")
    assert len(found) == 47
    assert {name for name, _ in found} == {
        "com.example.shop.import com.example.shop.model.Product;",
        "com.example.shop.import com.example.shop.model.ProductStatus;",
        "com.example.shop.import com.example.shop.service.PricingService;",
        "com.example.shop.import com.example.shop.store.InMemoryProductRepository;",
        "com.example.shop.import com.example.shop.store.ProductRepository;",
        "com.example.shop.Main",
        "com.example.shop.Main#main",
        "com.example.shop.model.Product",
        "com.example.shop.model.Product#sku",
        "com.example.shop.model.Product#priceCents",
        "com.example.shop.model.Product#status",
        "com.example.shop.model.Product#Product",
        "com.example.shop.model.Product#markOutOfStock",
        "com.example.shop.model.Product#total",
        "com.example.shop.model.Product#builder",
        "com.example.shop.model.Product.Builder",
        "com.example.shop.model.Product.Builder#sku",
        "com.example.shop.model.Product.Builder#priceCents",
        "com.example.shop.model.Product.Builder#Builder",
        "com.example.shop.model.Product.Builder#build",
        "com.example.shop.model.ProductStatus",
        "com.example.shop.model.ProductStatus#isBuyable",
        "com.example.shop.service.PricingService",
        "com.example.shop.service.PricingService#taxRate",
        "com.example.shop.service.PricingService#PricingService",
        "com.example.shop.service.PricingService#withTax",
        "com.example.shop.service.PricingService#defaultRate",
        "com.example.shop.store.import com.example.shop.model.Product;",
        "com.example.shop.store.import java.util.ArrayList;",
        "com.example.shop.store.import java.util.HashMap;",
        "com.example.shop.store.import java.util.List;",
        "com.example.shop.store.import java.util.Map;",
        "com.example.shop.store.InMemoryProductRepository",
        "com.example.shop.store.InMemoryProductRepository#rows",
        "com.example.shop.store.InMemoryProductRepository#save",
        "com.example.shop.store.InMemoryProductRepository#find",
        "com.example.shop.store.InMemoryProductRepository#all",
        "com.example.shop.store.ProductRepository",
        "com.example.shop.store.ProductRepository#save",
        "com.example.shop.store.ProductRepository#find",
        "com.example.shop.store.ProductRepository#all",
    }
