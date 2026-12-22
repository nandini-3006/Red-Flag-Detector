"""IN SIMPLE WORDS:
Finds stored reports that match a user's message using five signals: same link/phone/UPI, same
keywords, similar meaning (embeddings), same scam type and tricks, and how trusted and recent the
source is. A weak single signal is not enough. Each match carries the reasons it matched.
FLOW: message -> indicator lookup + keyword search + meaning search + category match -> combine -> ranked matches
WHAT'S INSIDE (technical, in easy words):
- class HybridSearcher(db, settings): finds stored intelligence that matches a message.
  .search(session, query_text, query_vec, indicator_pairs, limit, categories, tactics, explain) -> SearchOutcome
    Signals: exact indicator match, keyword coverage, semantic similarity, same category + shared tactics.
    Drops weak single-signal matches (meaning-only < 0.88, keyword-only < 0.30). Ranks by relevance,
    then reliability and freshness. explain=True also returns diagnostics.
  .nearest_records / .nearest_observations: vector search (pgvector on Postgres, Python on SQLite).
  .keyword_observations, .semantic_score.
- SearchHit: kind, id, scores, matched_indicators, relevance, rank_score, reasons; match_type -> indicator /
  keyword / semantic / hybrid / category.
- SearchOutcome: hits + which methods were used + errors + diagnostics.

Hybrid retrieval over intelligence records and user observations.

Five signals, each with its own retriever or ranking step:
1. Exact indicator lookup (URL / domain / phone / UPI ID / app): the strongest signal.
2. Keyword search: PostgreSQL full-text (`to_tsvector('simple', ...)`, language-agnostic, works for Indic
   scripts) or, on other databases, a LIKE filter scored in Python.
3. Semantic search: pgvector cosine distance (`<=>`), or in-Python cosine over stored JSON vectors.
4. Structured match: same scam category and shared scam tactics (records only). On its own this is a weak
   signal ("an advisory describes this TYPE of scam"): it is reported as match_type "category", ranks below
   content matches and is never treated as corroboration of the specific message.
5. Source reliability and freshness: used for ordering (not for the match strength itself).

Thresholds are not lowered. A report whose similarity is above the report floor but does not stand out from
the background ("near miss") is accepted only when an independent signal (keyword or category/tactic match)
corroborates it. Every hit carries the reasons it matched; `explain=True` also returns why candidates failed.

If semantic search is unavailable (no model, no vectors, failure) the other retrievers still run. Similarity
only says "this looks like known material"; the Risk Analyzer decides what it means.
"""

from __future__ import annotations

import logging
import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import IntelligenceSource, ScamIntelRecord, UserObservation, as_utc, utcnow
from app.db.repositories import RELEVANT_STATUSES, IndicatorRepository
from app.db.session import Database
from app.intelligence.normalization import keywords
from app.intelligence.similarity import cosine_many, freshness, reciprocal_rank_fusion

logger = logging.getLogger(__name__)

Kind = Literal["record", "observation"]
_PY_SCAN_LIMIT = 5000
_MARGIN_POOL = 16  # candidates used as the reference for the stand-out margin
_KEYWORD_MIN = 0.15  # minimum keyword coverage to count as a keyword hit
_KEYWORD_ONLY_MIN = 0.30  # a record found by keywords alone needs this coverage
_STRUCTURED_POOL = 200
_MAX_CATEGORY_ONLY = 3  # category-only hits in the final result
_GENERIC_CATEGORIES = {"unknown", "other", ""}
# Tactics too generic to say two scams are alike (almost every scam message uses them).
_GENERIC_TACTICS = {"urgency"}


@dataclass
class SearchHit:
    kind: Kind
    id: int
    keyword_score: float | None = None
    similarity: float | None = None
    near_miss: bool = False  # similarity above the report floor but not distinct from the background
    category_score: float | None = None  # same category (+ shared tactics); records only
    shared_tactics: list[str] = field(default_factory=list)
    matched_indicators: list[str] = field(default_factory=list)
    relevance: float = 0.0  # match strength 0..1 (used by the Risk Analyzer)
    rank_score: float = 0.0  # relevance adjusted for source reliability and freshness (ordering only)
    reasons: list[str] = field(default_factory=list)

    @property
    def match_type(self) -> str:
        if self.matched_indicators:
            return "indicator"
        if self.keyword_score is not None and self.similarity is not None:
            return "hybrid"
        if self.similarity is not None:
            return "semantic"
        if self.keyword_score is not None:
            return "keyword"
        return "category"


@dataclass
class SearchOutcome:
    hits: list[SearchHit] = field(default_factory=list)
    keyword_used: bool = False
    semantic_used: bool = False
    structured_used: bool = False
    errors: list[str] = field(default_factory=list)
    diagnostics: dict | None = None  # filled when explain=True


@dataclass
class _Semantic:
    kept: list[tuple[int, float]] = field(default_factory=list)
    near: list[tuple[int, float]] = field(default_factory=list)  # records only
    ranked: list[tuple[int, float]] = field(default_factory=list)
    median: float | None = None


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def _like_escape(token: str) -> str:
    return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _coverage(tokens: list[str], text_value: str | None) -> float:
    """Share of query tokens present (longer tokens weigh more), discounted for long documents, which
    contain many generic words by chance (a long article should not outrank a focused advisory)."""
    if not tokens or not text_value:
        return 0.0
    hay = text_value.lower()
    total = sum(len(t) for t in tokens)
    coverage = sum(len(t) for t in tokens if t in hay) / total if total else 0.0
    approx_words = len(hay) / 6
    if approx_words > 120:
        coverage /= 1.0 + math.log(approx_words / 120)
    return coverage


class HybridSearcher:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ---------------------------------------------------------------- keyword
    def _keyword(self, session: Session, model, tokens: list[str], limit: int, relevant_only: bool) -> list[tuple[int, float]]:
        if not tokens:
            return []
        status_filter = [model.status.in_(RELEVANT_STATUSES)] if relevant_only else []
        if self.db.is_postgres:
            table = model.__tablename__
            where_status = "AND status IN ('extracted','rules_extracted')" if relevant_only else ""
            sql = text(
                f"""SELECT id, search_text,
                           ts_rank(to_tsvector('simple', coalesce(search_text,'')), to_tsquery('simple', :q)) AS rank
                    FROM {table}
                    WHERE to_tsvector('simple', coalesce(search_text,'')) @@ to_tsquery('simple', :q) {where_status}
                    ORDER BY rank DESC LIMIT :n"""
            )
            rows = session.execute(sql, {"q": " | ".join(tokens), "n": limit * 4}).all()
        else:
            conds = [func.lower(model.search_text).like(f"%{_like_escape(t)}%", escape="\\") for t in tokens[:10]]
            rows = session.execute(
                select(model.id, model.search_text).where(or_(*conds), *status_filter).order_by(model.id.desc()).limit(400)
            ).all()
        scored = [(row[0], _coverage(tokens, row[1])) for row in rows]
        scored = [s for s in scored if s[1] >= _KEYWORD_MIN]
        scored.sort(key=lambda s: s[1], reverse=True)
        return scored[:limit]

    # ---------------------------------------------------------------- semantic
    def _semantic_full(self, session: Session, model, vec: list[float], limit: int, relevant_only: bool) -> _Semantic:
        """Nearest neighbours. Messages vs observations are compared symmetrically (absolute floor); messages vs
        published reports are asymmetric, so a report must also stand out from the other candidates (otherwise
        it is only a near miss, usable when another signal corroborates it)."""
        pool = max(_MARGIN_POOL, limit * 2)
        if self.db.vector_enabled:
            table = model.__tablename__
            where_status = "AND status IN ('extracted','rules_extracted')" if relevant_only else ""
            sql = text(
                f"""SELECT id, 1 - (embedding <=> CAST(:v AS vector)) AS sim FROM {table}
                    WHERE embedding IS NOT NULL {where_status}
                    ORDER BY embedding <=> CAST(:v AS vector) LIMIT :n"""
            )
            ranked = [(r[0], float(r[1])) for r in session.execute(sql, {"v": _vector_literal(vec), "n": pool}).all()]
        else:
            status_filter = [model.status.in_(RELEVANT_STATUSES)] if relevant_only else []
            rows = session.execute(
                select(model.id, model.embedding)
                .where(model.embedding.is_not(None), *status_filter)
                .order_by(model.id.desc())
                .limit(_PY_SCAN_LIMIT)
            ).all()
            if not rows:
                return _Semantic()
            sims = cosine_many(vec, [r[1] for r in rows])
            ranked = sorted(((r[0], s) for r, s in zip(rows, sims)), key=lambda x: x[1], reverse=True)[:pool]
        out = _Semantic(ranked=ranked)
        if not ranked:
            return out
        s = self.settings
        if model is ScamIntelRecord:
            out.median = statistics.median(sim for _, sim in ranked)
            for i, sim in ranked:
                if sim >= s.retrieval_record_strong_similarity or (
                    sim >= s.retrieval_record_min_similarity and sim - out.median >= s.retrieval_record_min_margin
                ):
                    out.kept.append((i, sim))
                elif sim >= s.retrieval_record_min_similarity:
                    out.near.append((i, sim))
        else:
            out.kept = [(i, sim) for i, sim in ranked if sim >= s.retrieval_min_similarity]
        out.kept = out.kept[:limit]
        out.near = out.near[: limit * 2]
        return out

    def _semantic(self, session: Session, model, vec: list[float], limit: int, relevant_only: bool) -> list[tuple[int, float]]:
        return self._semantic_full(session, model, vec, limit, relevant_only).kept

    # ---------------------------------------------------------------- structured (category + tactics)
    def _structured(self, session: Session, categories: list[str], tactics: list[str], limit: int) -> list[tuple[int, float, list[str]]]:
        cats = [c for c in dict.fromkeys(categories) if c not in _GENERIC_CATEGORIES]
        if not cats:
            return []
        wanted = {t for t in tactics if t not in _GENERIC_TACTICS}
        rows = session.execute(
            select(ScamIntelRecord.id, ScamIntelRecord.tactics)
            .where(ScamIntelRecord.status.in_(RELEVANT_STATUSES), ScamIntelRecord.scam_category.in_(cats))
            .order_by(ScamIntelRecord.published_at.desc().nullslast(), ScamIntelRecord.id.desc())
            .limit(_STRUCTURED_POOL)
        ).all()
        scored: list[tuple[int, float, list[str]]] = []
        for rid, rtactics in rows:
            shared = sorted(wanted & set(rtactics or []))
            overlap = len(shared) / len(wanted) if wanted else 0.0
            scored.append((rid, round(0.6 + 0.4 * overlap, 3), shared))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:limit]

    # ---------------------------------------------------------------- scoring helpers
    def semantic_score(self, sim: float | None, kind: Kind = "observation") -> float:
        """Map raw cosine (compressed range for E5 models) to 0..1: below the minimum -> 0,
        minimum..strong -> 0.3..0.7, strong..1.0 -> 0.7..1.0. Reports use their own (asymmetric) scale."""
        if sim is None:
            return 0.0
        s = self.settings
        lo, hi = (
            (s.retrieval_record_min_similarity, s.retrieval_record_strong_similarity)
            if kind == "record"
            else (s.retrieval_min_similarity, s.retrieval_strong_similarity)
        )
        if sim < lo:
            return 0.0
        if sim < hi:
            return 0.3 + 0.4 * (sim - lo) / max(hi - lo, 1e-6)
        return min(1.0, 0.7 + 0.3 * (sim - hi) / max(1.0 - hi, 1e-6))

    def _record_meta(self, session: Session, ids: list[int]) -> dict[int, tuple[float, datetime | None, str]]:
        if not ids:
            return {}
        rows = session.execute(
            select(ScamIntelRecord.id, IntelligenceSource.reliability, ScamIntelRecord.published_at, ScamIntelRecord.collected_at, ScamIntelRecord.title)
            .join(IntelligenceSource, IntelligenceSource.id == ScamIntelRecord.source_id)
            .where(ScamIntelRecord.id.in_(ids))
        ).all()
        return {r[0]: (float(r[1] or 0.5), r[2] or r[3], r[4]) for r in rows}

    # ---------------------------------------------------------------- public
    def nearest_records(self, session: Session, vec: list[float], *, limit: int = 5) -> list[tuple[int, float]]:
        """Relevant intelligence records closest to `vec` (report floor + stand-out margin applied)."""
        return self._semantic(session, ScamIntelRecord, vec, limit, True)

    def nearest_observations(self, session: Session, vec: list[float], *, limit: int = 5) -> list[tuple[int, float]]:
        return self._semantic(session, UserObservation, vec, limit, False)

    def keyword_observations(self, session: Session, text_value: str, *, limit: int = 5) -> list[tuple[int, float]]:
        return self._keyword(session, UserObservation, keywords(text_value), limit, False)

    def search(
        self,
        session: Session,
        query_text: str,
        query_vec: list[float] | None,
        indicator_pairs: list[tuple[str, str]],
        *,
        limit: int = 8,
        categories: list[str] | None = None,
        tactics: list[str] | None = None,
        explain: bool = False,
    ) -> SearchOutcome:
        outcome = SearchOutcome()
        tokens = keywords(query_text)
        hits: dict[tuple[Kind, int], SearchHit] = {}
        rankings: list[list[tuple[Kind, int]]] = []
        diag: dict = {"keyword_tokens": tokens, "categories": categories or [], "tactics": tactics or []}
        near_misses: dict[int, float] = {}

        def hit(kind: Kind, item_id: int) -> SearchHit:
            return hits.setdefault((kind, item_id), SearchHit(kind=kind, id=item_id))

        for kind, model, relevant_only in (("record", ScamIntelRecord, True), ("observation", UserObservation, False)):
            try:
                kw = self._keyword(session, model, tokens, limit, relevant_only)
                outcome.keyword_used = outcome.keyword_used or bool(tokens)
                for item_id, score in kw:
                    hit(kind, item_id).keyword_score = round(score, 3)
                rankings.append([(kind, i) for i, _ in kw])
                diag[f"keyword_{kind}s"] = [{"id": i, "coverage": round(sc, 3)} for i, sc in kw]
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                outcome.errors.append(f"keyword_search_failed:{kind}")
                logger.warning("keyword_search_failed kind=%s error=%s", kind, type(exc).__name__)
            if query_vec is not None:
                try:
                    sem = self._semantic_full(session, model, query_vec, limit, relevant_only)
                    outcome.semantic_used = True
                    for item_id, sim in sem.kept:
                        hit(kind, item_id).similarity = round(sim, 4)
                    rankings.append([(kind, i) for i, _ in sem.kept])
                    if kind == "record":
                        near_misses = {i: sim for i, sim in sem.near}
                    if explain:
                        diag[f"semantic_{kind}s"] = self._semantic_diagnostics(kind, sem)
                except Exception as exc:  # noqa: BLE001
                    session.rollback()
                    outcome.errors.append(f"semantic_search_failed:{kind}")
                    logger.warning("semantic_search_failed kind=%s error=%s", kind, type(exc).__name__)

        structured: dict[int, tuple[float, list[str]]] = {}
        if categories:
            try:
                for rid, score, shared in self._structured(session, categories, tactics or [], limit * 3):
                    structured[rid] = (score, shared)
                outcome.structured_used = True
                diag["structured_records"] = [{"id": i, "score": sc, "shared_tactics": sh} for i, (sc, sh) in structured.items()]
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                outcome.errors.append("structured_search_failed")
                logger.warning("structured_search_failed error=%s", type(exc).__name__)

        # Near misses become hits only with independent corroboration (keyword or category/tactic match).
        accepted_near: list[int] = []
        for rid, sim in near_misses.items():
            existing = hits.get(("record", rid))
            if (existing and existing.keyword_score is not None) or rid in structured:
                h = hit("record", rid)
                h.similarity, h.near_miss = round(sim, 4), True
                accepted_near.append(rid)
        diag["near_misses_accepted"] = accepted_near
        # Do not rely on vectors alone: a report below the strong value needs a second signal (keyword or
        # category/tactic match), and a keyword-only report needs solid coverage. Indicator hits are added later.
        dropped: list[dict] = []
        for key in list(hits):
            h = hits[key]
            if h.kind != "record" or h.near_miss:
                continue
            corroborated = h.keyword_score is not None or h.id in structured
            if h.similarity is not None and h.similarity < self.settings.retrieval_record_strong_similarity and not corroborated:
                dropped.append({"id": h.id, "reason": f"meaning similarity {h.similarity:.3f} only (below strong, no keyword or category match)"})
                del hits[key]
            elif h.similarity is None and h.keyword_score is not None and h.keyword_score < _KEYWORD_ONLY_MIN and h.id not in structured:
                dropped.append({"id": h.id, "reason": f"keyword coverage {h.keyword_score:.2f} only (needs {_KEYWORD_ONLY_MIN})"})
                del hits[key]
        diag["dropped_single_weak_signal"] = dropped
        # Structured scores attach to existing record hits; category-only hits need a shared tactic and are capped.
        category_only = 0
        for rid, (score, shared) in sorted(structured.items(), key=lambda x: x[1][0], reverse=True):
            if ("record", rid) in hits:
                hits[("record", rid)].category_score, hits[("record", rid)].shared_tactics = score, shared
            elif category_only < _MAX_CATEGORY_ONLY and shared:
                h = hit("record", rid)
                h.category_score, h.shared_tactics = score, shared
                category_only += 1

        if indicator_pairs:
            try:
                for ind in IndicatorRepository(session).find_matches(indicator_pairs):
                    label = f"{ind.kind}:{ind.normalized_value}"
                    if ind.record_id is not None:
                        h = hit("record", ind.record_id)
                    elif ind.observation_id is not None:
                        h = hit("observation", ind.observation_id)
                    else:
                        continue
                    if label not in h.matched_indicators:
                        h.matched_indicators.append(label)
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                outcome.errors.append("indicator_lookup_failed")
                logger.warning("indicator_lookup_failed error=%s", type(exc).__name__)

        fused = reciprocal_rank_fusion(rankings)
        top = max(fused.values(), default=0.0) or 1.0
        meta = self._record_meta(session, [h.id for h in hits.values() if h.kind == "record"])
        half_life = float(self.settings.intel_freshness_days)
        now = utcnow()
        for key, h in hits.items():
            self._score(h, fused.get(key, 0.0) / top)
            reliability, when, _ = meta.get(h.id, (0.5, None, "")) if h.kind == "record" else (0.45, None, "")
            age = (now - as_utc(when)).days if when else None
            h.rank_score = round(h.relevance * (0.85 + 0.15 * reliability) * (0.9 + 0.1 * freshness(age, half_life)), 4)

        outcome.hits = sorted(hits.values(), key=lambda h: (h.rank_score, h.relevance), reverse=True)[: limit * 2]
        if explain:
            diag["hits"] = [
                {
                    "kind": h.kind,
                    "id": h.id,
                    "title": (meta.get(h.id, (0.0, None, ""))[2] or "")[:120] if h.kind == "record" else "",
                    "match_type": h.match_type,
                    "relevance": h.relevance,
                    "rank_score": h.rank_score,
                    "reasons": h.reasons,
                }
                for h in outcome.hits
            ]
            outcome.diagnostics = diag
        return outcome

    def _score(self, h: SearchHit, fused_norm: float) -> None:
        """Match strength from the signals present, with a human-readable reason for each."""
        reasons: list[str] = []
        sem = 0.0
        if h.similarity is not None:
            if h.near_miss:
                sem = 0.3  # floor of the report scale: counts only because another signal corroborates it
                reasons.append(f"meaning similarity {h.similarity:.3f} (above the report floor, corroborated by another signal)")
            else:
                sem = self.semantic_score(h.similarity, h.kind)
                reasons.append(f"meaning similarity {h.similarity:.3f}")
        kw = 0.9 * (h.keyword_score or 0.0)
        if h.keyword_score is not None:
            reasons.append(f"keyword coverage {h.keyword_score:.2f}")
        content = h.similarity is not None or h.keyword_score is not None
        base = max(sem, kw)
        if h.similarity is not None and h.keyword_score is not None:
            base += 0.1  # found by both retrievers
        if h.category_score is not None:
            reasons.append("same scam category" + (f", shared tactics: {', '.join(h.shared_tactics)}" if h.shared_tactics else ""))
            if content:
                base += 0.05 * h.category_score
            else:
                base = 0.25 + 0.15 * (h.category_score - 0.6) / 0.4  # category-only: 0.25..0.40, a weak signal
        if content:
            base = 0.85 * min(1.0, base) + 0.15 * fused_norm
        if h.matched_indicators:
            base = max(base, 0.9)
            reasons.insert(0, f"exact indicator match: {', '.join(h.matched_indicators)}")
        h.relevance = round(min(1.0, base), 4)
        h.reasons = reasons

    def _semantic_diagnostics(self, kind: Kind, sem: _Semantic) -> dict:
        s = self.settings
        kept = {i for i, _ in sem.kept}
        near = {i for i, _ in sem.near}
        floor = s.retrieval_record_min_similarity if kind == "record" else s.retrieval_min_similarity
        rows = []
        for i, sim in sem.ranked[:10]:
            if i in kept:
                verdict = "match"
            elif i in near:
                verdict = (
                    f"near miss: not {s.retrieval_record_min_margin} above the background median {sem.median:.3f} and below "
                    f"strong {s.retrieval_record_strong_similarity}; counts only with keyword or category corroboration"
                )
            else:
                verdict = f"no match: below floor {floor}"
            rows.append({"id": i, "similarity": round(sim, 4), "result": verdict})
        return {"median_of_nearest": round(sem.median, 4) if sem.median is not None else None, "candidates": rows}
