"""IN SIMPLE WORDS:
Small maths helpers: how similar two embeddings are, how similar two texts are word by word, how to
merge several ranked lists, and how much newer reports count more than old ones.
FLOW: two items -> similarity score; several rankings -> one merged ranking; age -> freshness
WHAT'S INSIDE (technical, in easy words):
- cosine(a, b) / cosine_many(query, matrix): how similar two vectors are (0..1).
- shingles(text, n), jaccard(a, b), near_duplicate(a, b, threshold) -> bool: text overlap checks.
- reciprocal_rank_fusion(rankings, k) -> dict: merges several ranked lists into one.
- freshness(age_days, half_life_days) -> 0..1: newer reports score higher.

Similarity primitives used by retrieval and campaign detection.

- cosine similarity of (normalized) embeddings
- word-shingle Jaccard similarity for near-duplicate forwards with trivial edits
- reciprocal-rank fusion for hybrid search
- freshness decay for evidence age

Similarity is a retrieval signal, never proof of fraud on its own.
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Iterable, Sequence

from app.intelligence.normalization import WORD_RE, template_text


def cosine(a: Sequence[float] | None, b: Sequence[float] | None) -> float:
    if a is None or b is None or len(a) == 0 or len(a) != len(b):
        return 0.0
    try:
        import numpy as np

        va, vb = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
        return float(va @ vb / denom) if denom else 0.0
    except ImportError:  # pragma: no cover - numpy ships with sentence-transformers
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        return dot / (na * nb) if na and nb else 0.0


def cosine_many(query: Sequence[float], matrix: list[Sequence[float]]) -> list[float]:
    """Cosine of `query` against many vectors (vectorized when numpy is available)."""
    if not matrix:
        return []
    try:
        import numpy as np

        m = np.asarray(matrix, dtype=float)
        q = np.asarray(query, dtype=float)
        norms = np.linalg.norm(m, axis=1) * (np.linalg.norm(q) or 1.0)
        norms[norms == 0] = 1.0
        return [float(x) for x in (m @ q) / norms]
    except ImportError:  # pragma: no cover
        return [cosine(query, row) for row in matrix]


def shingles(text: str, n: int = 3) -> set[str]:
    words = WORD_RE.findall(template_text(text))
    if len(words) < n:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def near_duplicate(a: str, b: str, threshold: float = 0.85) -> bool:
    return jaccard(shingles(a), shingles(b)) >= threshold


def reciprocal_rank_fusion(rankings: Iterable[Sequence[Hashable]], k: int = 60) -> dict[Hashable, float]:
    """Combine ranked id lists; ids found by several retrievers rise to the top."""
    scores: dict[Hashable, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return scores


def freshness(age_days: float | None, half_life_days: float = 180.0) -> float:
    """1.0 for today, 0.5 after one half-life. Unknown age gets a neutral 0.5."""
    if age_days is None:
        return 0.5
    return max(0.0, min(1.0, 0.5 ** (max(0.0, age_days) / half_life_days)))
