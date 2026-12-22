"""IN SIMPLE WORDS:
Decides which scam campaign a new message belongs to: same template, very similar meaning, similar
meaning with the same scam type, or the same phone number / link.
FLOW: new message -> compare with campaigns -> best campaign or 'start a new one'
WHAT'S INSIDE (technical, in easy words):
- choose_cluster(vector, category, indicator_keys, candidates) -> Assignment | None:
  picks the scam campaign a new report belongs to (shared indicator, or similar vector + same category).
- update_centroid(centroid, count, vector) -> new average vector of a campaign.
- connected_groups(candidates) -> list[list[int]]: campaigns similar enough to be merged.
- ClusterCandidate / Assignment(campaign_id, similarity, method).

Incremental clustering of scam messages into campaigns.

A new item joins the most similar existing campaign when
  - cosine(item, campaign centroid) >= CAMPAIGN_JOIN_SIMILARITY (same message, reworded/translated), or
  - cosine >= CAMPAIGN_RELATED_SIMILARITY and both share the same known scam category, or
  - they share a non-official indicator (same phone number, UPI ID, domain or URL).
Otherwise it starts a new campaign. Centroids are running means of normalized embeddings.

`connected_groups` runs union-find over campaign centroids to merge campaigns that drifted together.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.intelligence.similarity import cosine, cosine_many

_WEAK_CATEGORIES = {"unknown", "other", ""}


@dataclass
class ClusterCandidate:
    id: int
    centroid: list[float] | None
    category: str
    indicators: set[str] = field(default_factory=set)
    size: int = 0


@dataclass
class Assignment:
    campaign_id: int
    similarity: float | None
    method: str


def choose_cluster(
    vector: list[float] | None,
    category: str,
    indicator_keys: set[str],
    candidates: list[ClusterCandidate],
    *,
    join: float,
    related: float,
) -> Assignment | None:
    if not candidates:
        return None
    with_vec = [c for c in candidates if c.centroid]
    sims: dict[int, float] = {}
    if vector is not None and with_vec:
        sims = dict(zip((c.id for c in with_vec), cosine_many(vector, [c.centroid for c in with_vec])))  # type: ignore[misc]

    best: tuple[float, Assignment] | None = None
    for c in candidates:
        sim = sims.get(c.id)
        method = None
        if sim is not None and sim >= join:
            method = "semantic"
        elif sim is not None and sim >= related and category not in _WEAK_CATEGORIES and c.category == category:
            method = "semantic+category"
        shared = indicator_keys & c.indicators
        if shared:
            method = f"{method}+indicator" if method else "indicator"
        if method is None:
            continue
        score = (sim or 0.0) + (0.1 if shared else 0.0)
        if best is None or score > best[0]:
            best = (score, Assignment(c.id, round(sim, 4) if sim is not None else None, method))
    return best[1] if best else None


def update_centroid(centroid: list[float] | None, count: int, vector: list[float] | None) -> list[float] | None:
    """Running mean of `count` existing members plus `vector`, re-normalized to unit length."""
    if vector is None:
        return centroid
    if not centroid or count <= 0:
        return list(vector)
    merged = [(c * count + v) / (count + 1) for c, v in zip(centroid, vector)]
    norm = sum(x * x for x in merged) ** 0.5 or 1.0
    return [x / norm for x in merged]


def connected_groups(candidates: list[ClusterCandidate], *, join: float, related: float) -> list[list[int]]:
    """Groups of campaign ids that should be merged (pairwise similarity rules, transitive closure)."""
    items = [c for c in candidates if c.centroid]
    parent = {c.id: c.id for c in items}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            sim = cosine(a.centroid, b.centroid)
            same_category = a.category == b.category and a.category not in _WEAK_CATEGORIES
            if sim >= join or (sim >= related and same_category) or (a.indicators & b.indicators):
                parent[find(a.id)] = find(b.id)

    groups: dict[int, list[int]] = {}
    for c in items:
        groups.setdefault(find(c.id), []).append(c.id)
    return [g for g in groups.values() if len(g) > 1]
