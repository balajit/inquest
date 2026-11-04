"""Okapi BM25 over tokenized documents. Self-contained and deterministic.

BM25 is a fixed, published formula, so this module implements it directly
instead of taking a native dependency: no index to persist, no vocabulary to
share, and the score is a pure function of the inputs. IDF uses the
non-negative variant ``ln(1 + (N - df + 0.5) / (df + 0.5))`` with the standard
``k1 = 1.2`` and ``b = 0.75`` saturation constants.
"""

from __future__ import annotations

import math

K1 = 1.2
B = 0.75


def score_documents(documents: list[list[str]], query_terms: list[str]) -> list[float]:
    """Score each document against the query terms, input order preserved.

    Documents that share no term with the query score exactly zero; callers
    treat zero as absence, never as a weak hit.
    """
    if not documents or not query_terms:
        return [0.0] * len(documents)
    unique_terms = list(dict.fromkeys(query_terms))
    doc_count = len(documents)
    doc_freq: dict[str, int] = {}
    for term in unique_terms:
        doc_freq[term] = sum(1 for tokens in documents if term in tokens)
    avg_len = sum(len(tokens) for tokens in documents) / doc_count
    idf = {
        term: math.log(1.0 + (doc_count - df + 0.5) / (df + 0.5))
        for term, df in doc_freq.items()
        if df > 0
    }
    scores: list[float] = []
    for tokens in documents:
        total = 0.0
        for term, weight in idf.items():
            freq = tokens.count(term)
            if freq == 0:
                continue
            denom = freq + K1 * (1.0 - B + B * (len(tokens) / avg_len if avg_len else 0.0))
            total += weight * freq * (K1 + 1.0) / denom
        scores.append(total)
    return scores
