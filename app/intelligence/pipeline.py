"""IN SIMPLE WORDS:
The main processing line for collected reports. For each item: skip it if already stored, check if it
is about a scam (keywords, then Gemini), pull out the scam details, clean the text, turn it into an
embedding (numbers that capture meaning) and save it. Rejected items are saved with the reason so they
can be checked again later. Every run is logged with its counts.
FLOW: item -> duplicate? -> scam-related? -> Gemini extraction -> search text -> embedding -> save + log run
WHAT'S INSIDE (technical, in easy words):
- class IngestionPipeline(db, settings): saves collected items into the database.
  .run_collector(collector) -> SourceRunStats: fetch new items -> skip duplicates -> relevance check ->
    extraction (Gemini or rules) -> indicators -> embedding -> save. Writes a CollectionRun row.
  .run_history(collector) -> SourceRunStats: same, for older pages, resuming from the saved cursor.
  .reprocess(limit, source_key, dry_run) -> dict: re-checks items rejected by an older filter version.
  .backfill() -> dict: gives pending / rules-only items a Gemini extraction and missing embeddings.
  .ensure_source(definition) -> int: creates the source row if needed.
- SourceRunStats: fetched, new, updated, duplicates, irrelevant, deferred, failed, gemini/rules counts.
- search_text_for(record, outcome) -> str: the text used for keyword search.

Ingestion pipeline: collector -> dedupe -> relevance -> extraction -> normalization -> embedding -> storage.

Per item:
1. content fingerprint (normalized title + text). Same source item with the same fingerprint = duplicate
   (unless it was rejected by an older relevance filter: then it is re-evaluated); same item with a new
   fingerprint = update; identical content already stored from elsewhere = duplicate.
2. relevance: keyword stage (taxonomy.relevance_check) then Gemini's own decision. Rejected items are kept as
   `irrelevant` rows WITH their text, rejection stage, reason and filter version, so they can be re-evaluated
   when the rules improve (`reprocess`), never silently lost.
3. extraction (Gemini, validated; rules fallback), indicator verification.
4. search text + multilingual embedding (skipped, not fatal, if embeddings are unavailable).
5. store record + indicators with provenance; official records are linked to matching campaigns.

Every item is processed in its own transaction: one malformed item cannot break a source run. Every run
(incremental, history, reprocess) is recorded in `collection_runs` for monitoring.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import func, select

from app.config import Settings
from app.db.models import CollectionRun, IntelligenceSource, ScamIntelRecord, utcnow
from app.db.repositories import IndicatorRepository, IntelRecordRepository, SourceRepository
from app.db.session import Database
from app.intelligence.campaign_tracker import CampaignTracker
from app.intelligence.collectors.base import CollectedItem, CollectionResult, Collector, SourceDefinition
from app.intelligence.collectors.registry import DEFINITIONS
from app.intelligence.embeddings import EmbeddingService
from app.intelligence.extraction import ExtractionOutcome, IntelExtractor
from app.intelligence.normalization import build_search_text, clean_text, content_fingerprint, language_of
from app.intelligence.taxonomy import FILTER_VERSION, relevance_check
from app.schemas.intelligence import VerificationStatus

logger = logging.getLogger(__name__)

MAX_CONTENT_CHARS = 20000


@dataclass
class SourceRunStats:
    source: str
    mode: str = "incremental"  # incremental | history | reprocess
    status: str = "ok"
    fetched: int = 0
    new: int = 0
    updated: int = 0
    duplicates: int = 0
    reevaluated: int = 0  # previously rejected items evaluated again with the current filter
    irrelevant: int = 0
    deferred: int = 0  # relevant only by lenient terms and Gemini unavailable/over budget: pending_extraction
    failed: int = 0
    gemini_extracted: int = 0
    rules_extracted: int = 0
    embedded: int = 0
    errors: list[str] = field(default_factory=list)
    cursor: str | None = None


def search_text_for(record: ScamIntelRecord, outcome: ExtractionOutcome | None = None) -> str:
    """What keyword and semantic search see for a record: original title and text plus the extracted fields."""
    model_summary = (record.provenance or {}).get("model_summary")
    return build_search_text(
        record.title,
        record.scam_type,
        ", ".join(record.impersonated_entities or []),
        record.modus_operandi,
        record.summary,
        model_summary,
        " ".join(record.warning_signs or []),
        (record.content or "")[:3000],
    )


class IngestionPipeline:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        extractor: IntelExtractor,
        embedder: EmbeddingService,
        tracker: CampaignTracker,
    ) -> None:
        self.db = db
        self.settings = settings
        self.extractor = extractor
        self.embedder = embedder
        self.tracker = tracker

    def ensure_source(self, definition: SourceDefinition) -> int:
        with self.db.session() as s:
            source = SourceRepository(s).ensure(
                key=definition.key,
                name=definition.name,
                organization=definition.organization,
                source_type=definition.source_type.value,
                verification_status=definition.verification_status.value,
                reliability=definition.reliability,
                homepage_url=definition.homepage_url,
                feed_url=definition.feed_url,
            )
            return source.id

    # ------------------------------------------------------------------------------------------ runs
    def run_collector(self, collector: Collector) -> SourceRunStats:
        """Incremental run: newest items, conditional GET, checkpoint update."""
        definition = collector.definition
        stats = SourceRunStats(source=definition.key)
        started = utcnow()
        source_id = self.ensure_source(definition)
        with self.db.session() as s:
            source = SourceRepository(s).get_by_key(definition.key)
            etag, last_modified = source.etag, source.last_modified  # type: ignore[union-attr]

        try:
            result = collector.collect(etag=etag, last_modified=last_modified)
        except Exception as exc:  # noqa: BLE001 - FetchError, ParseError or anything unexpected
            self._failed(definition.key, stats, exc, record_check=True)
            self._save_run(stats, started)
            return stats

        if result.not_modified:
            stats.status = "not_modified"
            with self.db.session() as s:
                src = SourceRepository(s).get_by_key(definition.key)
                SourceRepository(s).record_check(src, status="not_modified", ok=True)  # type: ignore[arg-type]
            logger.info("collector_not_modified source=%s", definition.key)
            self._save_run(stats, started)
            return stats

        self._process(source_id, definition, result, stats)
        with self.db.session() as s:
            src = SourceRepository(s).get_by_key(definition.key)
            SourceRepository(s).record_check(
                src,  # type: ignore[arg-type]
                status="ok" if result.items else "empty",
                ok=True,
                etag=result.etag,
                last_modified=result.last_modified,
                new_items=stats.new,
            )
        stats.status = "ok" if result.items else "empty"
        self._log_done(stats)
        self._save_run(stats, started)
        return stats

    def run_history(self, collector: Collector, *, max_pages: int, restart: bool = False) -> SourceRunStats | None:
        """Historical run: older pages from the saved cursor. Returns None when there is nothing to do."""
        definition = collector.definition
        if not definition.supports_history:
            return None
        source_id = self.ensure_source(definition)
        with self.db.session() as s:
            src = SourceRepository(s).get_by_key(definition.key)
            if restart:
                src.history_cursor, src.history_complete = None, False  # type: ignore[union-attr]
            if src.history_complete:  # type: ignore[union-attr]
                return None
            cursor = src.history_cursor  # type: ignore[union-attr]

        stats = SourceRunStats(source=definition.key, mode="history", cursor=cursor)
        started = utcnow()
        try:
            result = collector.collect_history(cursor=cursor, max_pages=max_pages)
        except Exception as exc:  # noqa: BLE001 - the cursor is kept, so the next run retries the same page
            self._failed(definition.key, stats, exc, record_check=False)
            self._save_run(stats, started)
            return stats

        self._process(source_id, definition, result, stats)
        with self.db.session() as s:
            src = SourceRepository(s).get_by_key(definition.key)
            src.history_cursor = result.next_cursor  # type: ignore[union-attr]
            src.history_complete = result.history_complete  # type: ignore[union-attr]
            src.history_last_run_at = utcnow()  # type: ignore[union-attr]
            src.items_collected = (src.items_collected or 0) + stats.new  # type: ignore[union-attr]
        stats.cursor = "complete" if result.history_complete else result.next_cursor
        stats.status = "ok" if result.items else "empty"
        self._log_done(stats)
        self._save_run(stats, started)
        return stats

    def _failed(self, key: str, stats: SourceRunStats, exc: Exception, *, record_check: bool) -> None:
        kind = getattr(exc, "kind", None) or f"{type(exc).__name__}"
        stats.status = "failed"
        stats.errors.append(kind)
        logger.warning("collector_failed source=%s mode=%s kind=%s", key, stats.mode, kind)
        if record_check:
            with self.db.session() as s:
                src = SourceRepository(s).get_by_key(key)
                SourceRepository(s).record_check(src, status="failed", ok=False, error=f"{kind}: {str(exc)[:300]}")  # type: ignore[arg-type]

    def _process(self, source_id: int, definition: SourceDefinition, result: CollectionResult, stats: SourceRunStats) -> None:
        stats.fetched = len(result.items)
        stats.errors.extend(result.warnings)
        for item in result.items:
            try:
                self._ingest(source_id, definition, item, stats)
            except Exception as exc:  # noqa: BLE001
                stats.failed += 1
                stats.errors.append(f"item_failed:{type(exc).__name__}")
                logger.exception("ingest_item_failed source=%s", definition.key)

    @staticmethod
    def _log_done(stats: SourceRunStats) -> None:
        logger.info(
            "collector_done source=%s mode=%s fetched=%d new=%d updated=%d duplicates=%d reevaluated=%d irrelevant=%d "
            "deferred=%d failed=%d gemini=%d rules=%d embedded=%d errors=%d cursor=%s",
            stats.source, stats.mode, stats.fetched, stats.new, stats.updated, stats.duplicates, stats.reevaluated,
            stats.irrelevant, stats.deferred, stats.failed, stats.gemini_extracted, stats.rules_extracted, stats.embedded,
            len(stats.errors), stats.cursor,
        )

    def _save_run(self, stats: SourceRunStats, started) -> None:
        try:
            with self.db.session() as s:
                s.add(
                    CollectionRun(
                        source_key=stats.source, mode=stats.mode, started_at=started, finished_at=utcnow(),
                        status=stats.status, fetched=stats.fetched, new=stats.new, updated=stats.updated,
                        duplicates=stats.duplicates, irrelevant=stats.irrelevant, failed=stats.failed,
                        gemini_extracted=stats.gemini_extracted, rules_extracted=stats.rules_extracted,
                        embedded=stats.embedded, deferred=stats.deferred, errors=[e[:80] for e in stats.errors[:20]], cursor=stats.cursor,
                    )
                )
        except Exception:  # noqa: BLE001 - monitoring must never break collection
            logger.exception("collection_run_save_failed source=%s", stats.source)

    # ------------------------------------------------------------------------------------------ items
    def _ingest(self, source_id: int, definition: SourceDefinition, item: CollectedItem, stats: SourceRunStats) -> None:
        title = clean_text(item.title)[:500]
        content = clean_text(item.content or item.summary)[:MAX_CONTENT_CHARS]
        summary = clean_text(item.summary)[:1500] or None
        if not title:
            stats.errors.append("item_without_title")
            return
        fp = content_fingerprint(title, content)

        with self.db.session() as s:
            repo = IntelRecordRepository(s)
            existing = repo.get_by_external(source_id, item.external_id)
            if existing is not None and existing.content_fingerprint == fp:
                if existing.status == "irrelevant" and (existing.filter_version or 0) < FILTER_VERSION:
                    stats.reevaluated += 1  # rejected under older rules; the source still lists it: re-evaluate
                else:
                    stats.duplicates += 1
                    return
            elif existing is None and repo.fingerprint_exists(fp):
                stats.duplicates += 1  # identical content already stored (e.g. republished under another id)
                return

            provenance = {
                "source_key": definition.key,
                "fetched_from": definition.feed_url.split("{")[0],
                "item_url": item.url,
                "collected_at": utcnow().isoformat(),
                "content_fingerprint": fp,
                "source_reliability": definition.reliability,
                **({"metadata": item.metadata} if item.metadata else {}),
            }
            is_new = existing is None
            record = existing or ScamIntelRecord(source_id=source_id, external_id=item.external_id[:300], content_fingerprint=fp, title=title)
            record.title = title
            record.url = (item.url or "")[:1000] or None
            record.published_at = item.published_at
            record.content_fingerprint = fp
            record.language = language_of(f"{title}\n{content}").value
            record.provenance = provenance
            if is_new:
                repo.add(record)
            self._evaluate(s, record, definition, content=content, summary=summary, stats=stats, is_new=is_new)

    def _evaluate(
        self, s, record: ScamIntelRecord, definition: SourceDefinition, *, content: str, summary: str | None,
        stats: SourceRunStats, is_new: bool,
    ) -> ExtractionOutcome:
        """Relevance + extraction + embedding for one record (new, re-collected or reprocessed)."""
        published = record.published_at.date().isoformat() if record.published_at else ""
        outcome = self.extractor.extract(
            title=record.title, body=content, source_name=definition.name, published=published,
            require_india=definition.require_india_relevance, lenient=definition.lenient_relevance,
        )
        record.filter_version = FILTER_VERSION
        if not outcome.is_fraud_related:
            self._mark_irrelevant(record, summary, content, outcome)
            stats.irrelevant += 1
            s.flush()
            return outcome
        if outcome.method == "rules" and outcome.needs_model:
            # Not searchable until Gemini confirms it (backfill picks pending_extraction records).
            record.status = "pending_extraction"
            record.is_fraud_related = False
            record.summary, record.content = summary, content
            record.search_text, record.embedding, record.embedding_model = None, None, None
            record.rejection_stage, record.rejection_reason = None, None
            record.extraction_error = (outcome.error or "")[:64] or None
            stats.deferred += 1
            s.flush()
            return outcome

        record.summary = summary
        record.content = content
        self._apply_extraction(record, outcome)
        record.search_text = search_text_for(record)
        vector = self.embedder.embed_one(record.search_text[:2000])
        record.embedding = vector
        record.embedding_model = self.embedder.model_name if vector else None
        s.flush()
        if vector:
            stats.embedded += 1
        stats.new += is_new
        stats.updated += not is_new
        stats.gemini_extracted += outcome.method == "gemini"
        stats.rules_extracted += outcome.method == "rules"

        origin = "official" if definition.verification_status == VerificationStatus.OFFICIAL else "news"
        indicators = IndicatorRepository(s)
        for ind in outcome.indicators:
            indicators.add(kind=ind.kind.value, value=ind.value, normalized=ind.normalized, origin=origin, record_id=record.id)
        if definition.verification_status == VerificationStatus.OFFICIAL and vector:
            self.tracker.corroborate_record(s, record)
        return outcome

    @staticmethod
    def _mark_irrelevant(record: ScamIntelRecord, summary: str | None, content: str | None, outcome: ExtractionOutcome) -> None:
        """Keep the text (bounded) and the reason, so a better filter can re-evaluate it later."""
        record.status = "irrelevant"
        record.is_fraud_related = False
        record.summary = (summary or "")[:1500] or None
        record.content = (content or "")[:MAX_CONTENT_CHARS] or None
        record.search_text = None
        record.embedding = None
        record.embedding_model = None
        record.impersonated_entities = []
        record.rejection_stage = outcome.rejection_stage or ("model" if outcome.method == "gemini" else "keyword")
        record.rejection_reason = (outcome.relevance_reason or "not fraud related")[:300]
        record.extraction_method = outcome.method
        record.extraction_model = outcome.model
        record.extraction_error = (outcome.error or "")[:64] or None

    @staticmethod
    def _apply_extraction(record: ScamIntelRecord, outcome: ExtractionOutcome) -> None:
        record.status = "extracted" if outcome.method == "gemini" else "rules_extracted"
        record.is_fraud_related = True
        record.rejection_stage = None
        record.rejection_reason = None
        record.scam_category = outcome.scam_category.value
        record.scam_type = (outcome.scam_type or "")[:80] or None
        record.channels = outcome.channels
        record.target_population = outcome.target_population
        record.tactics = outcome.tactics
        record.warning_signs = outcome.warning_signs
        record.recommendations = outcome.recommendations
        record.impersonated_entities = outcome.impersonated_entities
        record.modus_operandi = (outcome.modus_operandi or "")[:1000] or None
        record.extraction_method = outcome.method
        record.extraction_model = outcome.model
        record.extraction_error = (outcome.error or "")[:64] or None
        provenance = dict(record.provenance or {})
        if outcome.summary:
            provenance["model_summary"] = outcome.summary
        provenance["relevance"] = outcome.relevance_reason[:200]
        record.provenance = provenance

    # ------------------------------------------------------------------------------------------ reprocess
    def reprocess(self, *, limit: int, source_key: str | None = None, dry_run: bool = False) -> dict:
        """Re-evaluate records rejected by an OLDER relevance filter (filter_version < FILTER_VERSION).

        Idempotent: each evaluated record is stamped with the current FILTER_VERSION, so a second run finds
        nothing to do. Uses the stored text (title + content, or title + summary for rows stored before text
        was kept). --dry-run applies only the keyword stage and writes nothing."""
        with self.db.session() as s:
            stmt = (
                select(ScamIntelRecord.id)
                .join(IntelligenceSource, IntelligenceSource.id == ScamIntelRecord.source_id)
                .where(ScamIntelRecord.status == "irrelevant", func.coalesce(ScamIntelRecord.filter_version, 0) < FILTER_VERSION)
                .order_by(ScamIntelRecord.published_at.desc().nullslast(), ScamIntelRecord.id.desc())
                .limit(limit)
            )
            if source_key:
                stmt = stmt.where(IntelligenceSource.key == source_key)
            ids = list(s.scalars(stmt))
        report: dict = {"filter_version": FILTER_VERSION, "candidates": len(ids), "dry_run": dry_run, "now_relevant": 0,
                        "still_irrelevant": 0, "skipped": 0, "examples_now_relevant": [], "reasons_still_irrelevant": {}}
        stats_by_source: dict[str, SourceRunStats] = {}
        started = utcnow()
        for record_id in ids:
            try:
                with self.db.session() as s:
                    record = s.get(ScamIntelRecord, record_id)
                    definition = DEFINITIONS.get(record.source.key) if record else None
                    if record is None or definition is None:
                        report["skipped"] += 1
                        continue
                    content = record.content or "\n".join(p for p in (record.title, record.summary) if p)
                    if dry_run:
                        decision = relevance_check(
                            f"{record.title}\n{content}".lower(),
                            require_india=definition.require_india_relevance, lenient=definition.lenient_relevance,
                        )
                        relevant, reason = decision.relevant, decision.reason
                    else:
                        stats = stats_by_source.setdefault(definition.key, SourceRunStats(source=definition.key, mode="reprocess"))
                        stats.fetched += 1
                        outcome = self._evaluate(s, record, definition, content=content, summary=record.summary, stats=stats, is_new=False)
                        record.reprocessed_at = utcnow()
                        relevant, reason = outcome.is_fraud_related, record.rejection_reason or ""
                    if relevant:
                        report["now_relevant"] += 1
                        if len(report["examples_now_relevant"]) < 10:
                            report["examples_now_relevant"].append(f"{definition.key}: {record.title[:90]}")
                    else:
                        report["still_irrelevant"] += 1
                        key = (reason or "")[:80]
                        report["reasons_still_irrelevant"][key] = report["reasons_still_irrelevant"].get(key, 0) + 1
            except Exception:  # noqa: BLE001
                report["skipped"] += 1
                logger.exception("reprocess_failed record_id=%s", record_id)
        for stats in stats_by_source.values():
            self._save_run(stats, started)
        if ids and not dry_run:
            logger.info("reprocess_done candidates=%d now_relevant=%d still_irrelevant=%d", len(ids), report["now_relevant"], report["still_irrelevant"])
        return report

    # ------------------------------------------------------------------------------------------ backfill
    def backfill(self, *, limit: int = 20) -> dict[str, int]:
        """Upgrade rule-only (and pre-v2) records to Gemini extraction and embed records with no vector yet."""
        upgraded = embedded = rejected = 0
        with self.db.session() as s:
            ids = [r.id for r in IntelRecordRepository(s).needing_extraction(limit)] if self.extractor.gemini.available else []
        for record_id in ids:
            if self.extractor.gemini_disabled_reason or not self.extractor.budget_left:
                break
            try:
                with self.db.session() as s:
                    record = s.get(ScamIntelRecord, record_id)
                    if record is None or not record.content:
                        continue
                    definition = DEFINITIONS.get(record.source.key)
                    outcome = self.extractor.extract(
                        title=record.title, body=record.content, source_name=record.source.name,
                        published=record.published_at.date().isoformat() if record.published_at else "",
                        require_india=bool(definition and definition.require_india_relevance),
                        lenient=bool(definition and definition.lenient_relevance),
                    )
                    if outcome.method != "gemini":
                        continue
                    if not outcome.is_fraud_related:
                        self._mark_irrelevant(record, record.summary, record.content, outcome)
                        record.filter_version = FILTER_VERSION
                        rejected += 1
                        continue
                    self._apply_extraction(record, outcome)
                    record.search_text = search_text_for(record)
                    vector = self.embedder.embed_one(record.search_text[:2000])
                    if vector:
                        record.embedding = vector
                        record.embedding_model = self.embedder.model_name
                    origin = "official" if record.source.verification_status == VerificationStatus.OFFICIAL.value else "news"
                    for ind in outcome.indicators:
                        IndicatorRepository(s).add(kind=ind.kind.value, value=ind.value, normalized=ind.normalized, origin=origin, record_id=record.id)
                    upgraded += 1
            except Exception:  # noqa: BLE001
                logger.exception("backfill_extraction_failed record_id=%s", record_id)
        if self.embedder.available:
            with self.db.session() as s:
                for record in IntelRecordRepository(s).missing_embeddings(limit * 5):
                    vector = self.embedder.embed_one((record.search_text or record.title)[:2000])
                    if vector is None:
                        break
                    record.embedding = vector
                    record.embedding_model = self.embedder.model_name
                    embedded += 1
        if upgraded or embedded or rejected:
            logger.info("backfill_done upgraded=%d rejected=%d embedded=%d", upgraded, rejected, embedded)
        return {"upgraded_to_gemini": upgraded, "rejected_by_model": rejected, "embedded": embedded}
