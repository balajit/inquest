"""Question loading. External files in, frozen values out; files stay outside the repo."""

from __future__ import annotations

import json
from pathlib import Path

from inquest.routing.model import RepoEntry
from tests.benchmark.model import BenchQuestion


def load_questions(path: str | Path) -> list[BenchQuestion]:
    """Load a question file. Accepts a bare array or an object with questions."""
    raw: object = json.loads(Path(path).read_text(encoding="utf-8"))
    items: object = raw.get("questions") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError(f"question file has no question array: {path}")
    return [BenchQuestion.model_validate(item) for item in items]


def load_inventory(path: str | Path) -> list[RepoEntry]:
    """Load an inventory file. Accepts a bare array or an object with repos."""
    raw: object = json.loads(Path(path).read_text(encoding="utf-8"))
    items: object = raw.get("repos") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError(f"inventory file has no repos array: {path}")
    return [RepoEntry.model_validate(item) for item in items]


def select_questions(
    questions: list[BenchQuestion],
    only: tuple[str, ...] | None = None,
    band: str | None = None,
) -> list[BenchQuestion]:
    """Filter by id or band. No filter returns everything, in file order."""
    selected = list(questions)
    if only:
        wanted = set(only)
        selected = [question for question in selected if question.id in wanted]
    if band is not None:
        selected = [question for question in selected if question.band == band]
    return selected


def example_questions() -> list[BenchQuestion]:
    """Synthetic self-test set. No estate identifiers, safe to commit."""
    return [
        BenchQuestion(
            id="E01",
            band="accurate",
            query="checkout 500 on /orders at peak",
            expected_services_top_k=("shop",),
            notes="Ref hit on orders grounds shop first.",
        ),
        BenchQuestion(
            id="E02",
            band="fuzzy",
            query="pricing rule misfires on premium carts",
            expected_services_top_k=("pricing", "premiums"),
            notes="Name overlap only; order between the two is stable but unasserted.",
        ),
        BenchQuestion(
            id="E03",
            band="fake",
            query="warehouse lighting retrofit slips",
            notes="No signal; blind routing is the correct outcome.",
        ),
    ]


def example_inventory() -> list[RepoEntry]:
    """Synthetic inventory matching the example set. No estate identifiers."""
    return [
        RepoEntry(
            repo_root="shop/checkout",
            service_names=("checkout-handler",),
            datasource_ids=("shop",),
            owns=("orders", "cart"),
        ),
        RepoEntry(
            repo_root="shop/pricing",
            service_names=("pricing-engine", "premiums-engine"),
            datasource_ids=("pricing", "premiums"),
            owns=("price_rule",),
        ),
    ]


__all__ = [
    "example_inventory",
    "example_questions",
    "load_inventory",
    "load_questions",
    "select_questions",
]
