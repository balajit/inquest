"""Branch-fact unit tests: decisions, combinations, caps, and fallthroughs.

Inline Java corpora only: the shared sample-java fixtures pin facts counts,
so branch goldens live here and never touch those trees.
"""

from __future__ import annotations

import re

from inquest.code_intel.branches import (
    BranchDocument,
    BranchRequest,
    CodeBranchService,
)
from inquest.code_intel.java.branches import resolve_java_branches
from inquest.code_intel.model import RevisionScope

_FACT_ID = re.compile(r"^[0-9a-f]{16}$")

_BASIC = """package com.example.shop;

public class Pricing {
    public int price(boolean active, boolean member, int tier) {
        if (!active && member) {
            return base(tier);
        } else if (tier > 1) {
            return plus(tier);
        } else {
            return flat();
        }
    }
}
"""

_MISSING_ELSE = """class Gates {
    int level(boolean flag, int x) {
        if (flag) {
            return one();
        }
        return pick(x);
    }
    int choose(int x) {
        return (x > 0) ? one() : 0;
    }
    int band(int x) {
        switch (x) {
            case 1:
                return 10;
            default:
                return 0;
        }
    }
    int one() { return 1; }
    int pick(int x) { return x; }
}
"""

_WIDE = """class Big {
    boolean check(boolean a, boolean b, boolean c, boolean d, boolean e) {
        if (a && b && c && d && e) {
            return true;
        }
        return false;
    }
    boolean deny(boolean a, boolean b) {
        if (!(a && b)) {
            return true;
        }
        return false;
    }
}
"""

_MANY_RETURNS = """class Noisy {
    int m() {
        if (true) {
            return 1;
            return 2;
            return 3;
            return 4;
            return 5;
            return 6;
            return 7;
            return 8;
            return 9;
            return 10;
        }
        return 0;
    }
}
"""


def _scope() -> RevisionScope:
    return RevisionScope(repo_ref="fixture-repo", revision="abc123")


def test_if_else_if_chain_yields_two_facts() -> None:
    """Else-if is a nested if_statement, so the chain is two facts, not one."""
    facts = resolve_java_branches([("Pricing.java", _BASIC)], _scope())
    assert [fact.line for fact in facts] == [5, 7]
    outer, inner = facts
    assert outer.condition == "!active && member"
    assert outer.norm_tree == "(NOT active) AND member"
    assert outer.true_range == (5, 7)
    assert outer.false_range == (7, 11)
    assert outer.mutated_state == ("return", "call base")
    assert inner.condition == "tier > 1"
    assert inner.true_range == (7, 9)
    assert inner.false_range == (9, 11)
    assert inner.mutated_state == ("return", "call plus", "return", "call flat")
    for fact in facts:
        assert _FACT_ID.match(fact.fact_id)
        assert fact.certainty == "observed"
        assert fact.truncated is False


def test_and_chain_truth_table_counts_binary() -> None:
    """Two conjuncts yield four rows with first-match arm outcomes."""
    facts = resolve_java_branches([("Pricing.java", _BASIC)], _scope())
    rows = facts[0].combo_rows
    assert [(row.conjunct, row.outcome) for row in rows] == [
        ("NOT active && NOT member", "false-arm"),
        ("NOT active && member", "true-arm"),
        ("active && NOT member", "false-arm"),
        ("active && member", "false-arm"),
    ]


def test_missing_else_points_at_fallthrough_line() -> None:
    """No else means the false range is the single line after the statement."""
    facts = resolve_java_branches([("Gates.java", _MISSING_ELSE)], _scope())
    level = next(fact for fact in facts if fact.line == 3)
    assert level.condition == "flag"
    assert level.norm_tree == "flag"
    assert level.true_range == (3, 5)
    assert level.false_range == (6, 6)
    assert level.mutated_state == ("return", "call one")
    assert [(row.conjunct, row.outcome) for row in level.combo_rows] == [
        ("NOT flag", "false-arm"),
        ("flag", "true-arm"),
    ]


def test_ternary_covers_both_arms() -> None:
    """Ternary arms are always both present, so ranges are exact spans."""
    facts = resolve_java_branches([("Gates.java", _MISSING_ELSE)], _scope())
    choose = next(fact for fact in facts if fact.line == 9)
    assert choose.condition == "x > 0"
    assert choose.true_range == (9, 9)
    assert choose.false_range == (9, 9)
    assert choose.mutated_state == ("call one",)


def test_switch_models_arms_as_rows() -> None:
    """Switch labels are not boolean, so each arm is one row, not a table."""
    facts = resolve_java_branches([("Gates.java", _MISSING_ELSE)], _scope())
    band = next(fact for fact in facts if fact.line == 12)
    assert band.condition == "switch (x)"
    assert band.norm_tree == "SWITCH (x) IN {case 1, default}"
    assert band.true_range == (12, 17)
    assert band.false_range == (15, 16)
    assert [(row.conjunct, row.value, row.outcome) for row in band.combo_rows] == [
        ("x == case 1", True, "arm 13-14"),
        ("default", True, "arm 15-16"),
    ]
    assert band.mutated_state == ("arm case 1 13-14", "arm default 15-16")


def test_wide_chain_caps_with_partial_and_truncated() -> None:
    """Five conjuncts exceed the table budget: first sixteen rows, marked."""
    facts = resolve_java_branches([("Big.java", _WIDE)], _scope())
    check = next(fact for fact in facts if fact.line == 3)
    assert check.norm_tree == "a AND b AND c AND d AND e"
    assert len(check.combo_rows) == 16
    assert check.certainty == "partial"
    assert check.truncated is True
    assert check.true_range == (3, 5)
    assert check.false_range == (6, 6)


def test_negation_distributes_over_and() -> None:
    """NOT pushes through && by De Morgan instead of sticking to the group."""
    facts = resolve_java_branches([("Big.java", _WIDE)], _scope())
    deny = next(fact for fact in facts if fact.line == 9)
    assert deny.condition == "!(a && b)"
    assert deny.norm_tree == "(NOT a) OR (NOT b)"
    assert [row.outcome for row in deny.combo_rows] == [
        "true-arm",
        "true-arm",
        "true-arm",
        "false-arm",
    ]


def test_mutation_summaries_bound_with_overflow_marker() -> None:
    """More than eight top-level statements collapse to a +N marker, counted."""
    facts = resolve_java_branches([("Noisy.java", _MANY_RETURNS)], _scope())
    assert len(facts) == 1
    assert facts[0].mutated_state == tuple(["return"] * 8 + ["+2 more"])


def test_fact_ids_stable_and_ordered() -> None:
    """Same input resolves identically; output follows file, line, identity."""

    def run() -> list[str]:
        return [
            fact.fact_id
            for fact in resolve_java_branches(
                [("B.java", _MISSING_ELSE), ("A.java", _BASIC)], _scope()
            )
        ]

    first, second = run(), run()
    assert first == second
    assert all(_FACT_ID.match(fact_id) for fact_id in first)


def test_service_skips_non_java_and_oversized() -> None:
    """Python and over-cap files never reach the extractor; Java does."""
    from inquest.code_intel.config import CodeIntelligenceConfig

    cap = CodeIntelligenceConfig().max_file_bytes
    request = BranchRequest(
        scope=_scope(),
        documents=[
            BranchDocument(path="Pricing.java", text=_BASIC),
            BranchDocument(path="notes.py", text="x = 1\n"),
            BranchDocument(path="Big.java", text="class A {}\n" + "x" * (cap + 1)),
            BranchDocument(path="readme.txt", text="no decisions here\n"),
        ],
    )
    result = CodeBranchService().resolve(request)
    assert [fact.file for fact in result.facts] == ["Pricing.java"] * 2
    assert [fact.line for fact in result.facts] == [5, 7]
