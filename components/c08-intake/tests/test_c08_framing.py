"""C08 slice-2 tests: deterministic framing, carve-outs, precision extraction."""

from __future__ import annotations

from inquest.intake.framing import (
    extract_references,
    fingerprint_problem,
    normalize_problem,
    resolve_kind,
)
from inquest.intake.model import JobKind


def test_normalize_collapses_whitespace_and_case() -> None:
    """Whitespace variants and case fold to one canonical form."""
    assert normalize_problem("  Checkout   500\nON /orders ") == "checkout 500 on /orders"
    assert normalize_problem("Orders:28000") == normalize_problem("  orders:28000\n")


def test_normalize_applies_nfkc() -> None:
    """Fullwidth unicode folds to ascii before hashing."""
    assert normalize_problem("ｏｒｄｅｒｓ:28000") == "orders:28000"


def test_fingerprint_is_deterministic_with_prefix() -> None:
    """Same tenant plus same text shares frame and digest."""
    first_id, first_digest = fingerprint_problem("t", "orders:28000 is missing")
    second_id, second_digest = fingerprint_problem("t", "orders:28000 is missing")
    assert (first_id, first_digest) == (second_id, second_digest)
    assert first_id.startswith("frm_")
    assert len(first_id) == len("frm_") + 16
    assert len(first_digest) == 64
    int(first_id[len("frm_") :], 16)
    int(first_digest, 16)


def test_fingerprint_normalization_equivalence() -> None:
    """Case and whitespace variants share the frame; tenants never do."""
    base = fingerprint_problem("t", "orders:28000 is missing")
    assert fingerprint_problem("t", "  ORDERS:28000   IS missing\n") == base
    other = fingerprint_problem("other", "orders:28000 is missing")
    assert other != base


def test_extract_precision_order_and_english_drop() -> None:
    """Investigation ids first, then table:pk, then structured terms, English dropped."""
    refs = extract_references("i-abc123 said orders:28000 is missing, check offer_id please")
    kinds = [ref.kind for ref in refs]
    values = [ref.value for ref in refs]
    assert kinds[0] == "investigation"
    assert values[0] == "i-abc123"
    assert ("term", "orders:28000") in [(ref.kind, ref.value) for ref in refs]
    assert ("term", "offer_id") in [(ref.kind, ref.value) for ref in refs]
    assert all(value not in {"missing", "check", "please", "said"} for value in values)


def test_extract_full_uuid_and_structured_terms() -> None:
    """Full UUIDs route as investigations; numerics and underscored tokens route as terms."""
    full = "123e4567-e89b-12d3-a456-426614174000"
    refs = extract_references(f"what did {full} conclude about 28000 and offer_id?")
    assert refs[0].kind == "investigation"
    assert refs[0].value == full
    values = [ref.value for ref in refs if ref.kind == "term"]
    assert "28000" in values
    assert "offer_id" in values


def test_extract_bare_english_drops() -> None:
    """Prose with no machine shapes yields no references."""
    assert extract_references("missing checkout please investigate") == ()


def test_extract_dedups_case_insensitive_first_wins() -> None:
    """Repeats collapse case-insensitively, keeping the first form."""
    refs = extract_references("ORDERS:28000 orders:28000 ORDERS:28000")
    assert len(refs) == 1
    assert refs[0].value == "ORDERS:28000"


def test_kind_lookup_outranks_incident_nouns() -> None:
    """An investigation id forces lookup even beside incident nouns."""
    refs = extract_references("i-abc123 orders:28000 is missing, checkout 500s")
    assert resolve_kind("i-abc123 orders:28000 is missing, checkout 500s", refs) is JobKind.LOOKUP


def test_kind_lookup_outranks_meta_words() -> None:
    """Investigation carve-out wins over platform-subject words."""
    refs = extract_references("i-abc123 triage the orchestrator frame")
    assert resolve_kind("i-abc123 triage the orchestrator frame", refs) is JobKind.LOOKUP


def test_kind_meta_without_investigation() -> None:
    """Platform-subject text without a UUID routes meta."""
    refs = extract_references("triage the orchestrator frame")
    assert resolve_kind("triage the orchestrator frame", refs) is JobKind.META_INVESTIGATION


def test_kind_defaults_incident() -> None:
    """Otherwise the problem is an incident, never inferred."""
    text = "orders:28000 is missing, checkout 500 on /orders"
    refs = extract_references(text)
    assert resolve_kind(text, refs) is JobKind.INCIDENT
