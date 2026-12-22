"""IN SIMPLE WORDS:
Builds the health report: how many reports are stored, by source, category and status, how many have
embeddings, why reports were rejected, what each collection run did, and (explain) why stored reports
match a message or not.
FLOW: database rows + run log -> counts and reasons -> status report / explanation
WHAT'S INSIDE (technical, in easy words):
- record_statistics(session) -> dict: records by status and source, date ranges, usable records per category,
  rejection reasons, how many await reprocessing.
- run_statistics(session) -> dict: totals per source and mode plus the 30 latest CollectionRun rows.
- explain_match(runtime, message) -> dict: read-only; shows indicators, tactics, categories and each search
  candidate with the reason it was kept or dropped. Used by POST /intel/explain and 'worker explain'.

Monitoring statistics for the Scam Intelligence Platform (counts and metadata only, no message content).

Lifetime totals come from the stored rows (intel_records, intel_sources). Per-run numbers (duplicates,
failed items, fetched counts) are not properties of stored rows, so they come from `collection_runs`.
Used by `worker status` and GET /api/v1/intel/status.
"""

from __future__ import annotations

from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import CollectionRun, IntelligenceSource, ScamIntelRecord
from app.db.repositories import RELEVANT_STATUSES
from app.intelligence.indicators import extract_indicators
from app.intelligence.taxonomy import FILTER_VERSION, detect_tactics, infer_categories


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def record_statistics(s: Session) -> dict:
    rows = s.execute(
        select(
            IntelligenceSource.key,
            ScamIntelRecord.status,
            ScamIntelRecord.scam_category,
            ScamIntelRecord.embedding.is_not(None),
            ScamIntelRecord.search_text,
            ScamIntelRecord.warning_signs,
            ScamIntelRecord.tactics,
            ScamIntelRecord.impersonated_entities,
            ScamIntelRecord.modus_operandi,
            ScamIntelRecord.provenance,
            ScamIntelRecord.extraction_method,
            ScamIntelRecord.rejection_stage,
            ScamIntelRecord.rejection_reason,
            ScamIntelRecord.filter_version,
            ScamIntelRecord.published_at,
        ).join(IntelligenceSource, IntelligenceSource.id == ScamIntelRecord.source_id)
    ).all()

    by_status: Counter = Counter()
    by_source: dict[str, Counter] = {}
    by_category: Counter = Counter()
    quality: Counter = Counter()
    rejections: Counter = Counter()
    published: dict[str, list] = {}
    stale_rejections = 0
    for (key, status, category, has_vec, search_text, signs, tactics, entities, modus, prov, method,
         stage, reason, fversion, pub) in rows:
        by_status[status] += 1
        src = by_source.setdefault(key, Counter())
        src["total"] += 1
        src[status] += 1
        if pub is not None:
            published.setdefault(key, []).append(pub)
        if status in RELEVANT_STATUSES:
            by_category[category] += 1
            quality["usable"] += 1
            quality["with_embedding"] += bool(has_vec)
            quality["with_search_text"] += bool(search_text)
            quality["searchable_semantic_and_keyword"] += bool(has_vec and search_text)
            quality["with_warning_signs"] += bool(signs)
            quality["with_tactics"] += bool(tactics)
            quality["with_impersonated_entities"] += bool(entities)
            quality["with_modus_operandi"] += bool(modus)
            quality["with_model_summary"] += bool((prov or {}).get("model_summary"))
            quality["extracted_by_gemini"] += method == "gemini"
            quality["extracted_by_rules_only"] += method == "rules"
            quality["category_unknown_or_other"] += category in ("unknown", "other")
            src["searchable"] += bool(search_text)
            src["embedded"] += bool(has_vec)
        elif status == "irrelevant":
            rejections[f"{stage or 'unrecorded (before v2)'}: {(reason or 'no reason stored')[:90]}"] += 1
            stale_rejections += (fversion or 0) < FILTER_VERSION
    return {
        "records_total": len(rows),
        "records_by_status": dict(by_status),
        "records_by_source": {k: dict(v) for k, v in sorted(by_source.items())},
        "published_date_range_by_source": {
            k: {"oldest": _iso(min(v)), "newest": _iso(max(v))} for k, v in sorted(published.items())
        },
        "usable_by_category": dict(by_category.most_common()),
        "usable_quality": dict(quality),
        "rejections": {
            "filter_version": FILTER_VERSION,
            "awaiting_reprocess_with_current_filter": stale_rejections,
            "by_stage_and_reason": dict(rejections.most_common(25)),
        },
    }


def run_statistics(s: Session, *, recent: int = 30) -> dict:
    sums = s.execute(
        select(
            CollectionRun.source_key,
            CollectionRun.mode,
            func.count(),
            func.sum(CollectionRun.fetched),
            func.sum(CollectionRun.new),
            func.sum(CollectionRun.updated),
            func.sum(CollectionRun.duplicates),
            func.sum(CollectionRun.irrelevant),
            func.sum(CollectionRun.failed),
            func.sum(CollectionRun.gemini_extracted),
            func.sum(CollectionRun.rules_extracted),
            func.count().filter(CollectionRun.status == "failed"),
            func.max(CollectionRun.started_at),
            func.sum(CollectionRun.deferred),
        ).group_by(CollectionRun.source_key, CollectionRun.mode)
    ).all()
    lifetime = [
        {
            "source": r[0], "mode": r[1], "runs": r[2], "fetched": r[3] or 0, "new": r[4] or 0, "updated": r[5] or 0,
            "duplicates": r[6] or 0, "irrelevant": r[7] or 0, "failed_items": r[8] or 0, "gemini_extracted": r[9] or 0,
            "rules_extracted": r[10] or 0, "failed_runs": r[11] or 0, "last_run_at": _iso(r[12]),
            "deferred_for_model": r[13] or 0,
        }
        for r in sums
    ]
    latest = s.scalars(select(CollectionRun).order_by(CollectionRun.started_at.desc(), CollectionRun.id.desc()).limit(recent)).all()
    return {
        "lifetime_by_source_and_mode": lifetime,
        "recent_runs": [
            {
                "source": r.source_key, "mode": r.mode, "status": r.status, "started_at": _iso(r.started_at),
                "finished_at": _iso(r.finished_at), "fetched": r.fetched, "new": r.new, "updated": r.updated,
                "duplicates": r.duplicates, "irrelevant": r.irrelevant, "failed": r.failed,
                "gemini_extracted": r.gemini_extracted, "rules_extracted": r.rules_extracted, "embedded": r.embedded,
                "deferred_for_model": r.deferred or 0,
                "errors": r.errors or [], "cursor": r.cursor,
            }
            for r in latest
        ],
    }


def explain_match(runtime, message: str) -> dict:
    """Read-only retrieval diagnosis for one message: the signals extracted by rules, every retriever's
    candidates, why near misses and non-matches failed, and the final ranked hits with their reasons.

    Uses the same searcher as Agent 2. Gemini is not called (no cost); in a real investigation Gemini may add
    a category or tactics, which can add category/tactic matches. The message is not stored or logged."""
    from app.utils.input_normalizer import normalize  # Agent 1's normalizer, as used by the Investigator

    if runtime.db is None or runtime.searcher is None:
        return {"error": "intelligence database not configured"}
    s = runtime.settings
    norm = normalize(message, max_llm_chars=s.triage_max_llm_chars, max_detection_chars=s.triage_max_detection_chars)
    indicators = extract_indicators(norm.clean)
    hits = detect_tactics(norm.match_text)
    tactics = list(dict.fromkeys(h.tactic.value for h in hits))
    risky_link = any(i.kind.value == "url" and i.risk_notes for i in indicators)
    categories = [c.value for c in infer_categories(norm.match_text, {h.tactic for h in hits}, has_risky_link=risky_link)]
    vector = runtime.embedder.embed_one(norm.clean[:2000]) if runtime.embedder.available else None
    pairs = [(i.kind.value, i.normalized) for i in indicators if not i.is_official]
    with Session(runtime.db.engine) as session:
        try:
            outcome = runtime.searcher.search(
                session, norm.clean, vector, pairs, limit=8, categories=categories, tactics=tactics, explain=True
            )
            usable = session.scalar(select(func.count()).where(ScamIntelRecord.status.in_(RELEVANT_STATUSES))) or 0
        finally:
            session.rollback()
    return {
        "usable_records_in_database": usable,
        "semantic_search": "used" if vector is not None else f"unavailable ({runtime.embedder.last_error or 'embeddings disabled'})",
        "indicators": [f"{i.kind.value}:{i.normalized}" for i in indicators],
        "errors": outcome.errors,
        **(outcome.diagnostics or {}),
        "verdict_note": "Hits are evidence candidates; the Risk Analyzer decides how much each one counts.",
    }
