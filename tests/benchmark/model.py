"""Benchmark values. Frozen questions in; JSON-able traces out."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class BenchQuestion(BaseModel):
    """One benchmark ask. Expected services reference the loaded inventory."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, description="Stable question id, e.g. A01.")
    band: Literal["accurate", "fuzzy", "fake"] = Field(description="Question band.")
    kind: str = Field(default="incident", description="Investigation kind token.")
    query: str = Field(default="", description="Turn focus text.")
    expected_services_top_k: tuple[str, ...] = Field(
        default=(), description="Datasource ids expected in the top-k hints."
    )
    expected_evidence: dict[str, object] | None = Field(
        default=None, description="Evidence expectations; None means pending."
    )
    forbidden: tuple[str, ...] = Field(default=(), description="Verdicts that must never occur.")
    notes: str = Field(default="", description="Reviewer notes, never asserted.")


class BenchVerdict(BaseModel):
    """One question's verdict. Derived, never stored with the question."""

    model_config = ConfigDict(frozen=True)

    question_id: str = Field(description="Question answered.")
    passed: bool = Field(description="All applicable checks passed.")
    checks: dict[str, bool] = Field(default_factory=dict, description="Named check outcomes.")
    notes: str = Field(default="", description="Why, in one line.")


__all__ = ["BenchQuestion", "BenchVerdict"]
