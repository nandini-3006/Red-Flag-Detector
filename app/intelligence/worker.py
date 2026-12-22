"""IN SIMPLE WORDS:
The background collector and its commands. Every few hours it collects new reports from each source,
collects some older ones, re-checks rejected reports, finishes reports Gemini skipped, and updates
campaigns. Commands: init-db, collect, run, history, reprocess, explain, trends, warmup, status.
FLOW: every N hours: new items -> older pages -> re-check rejected -> Gemini backfill -> update campaigns
WHAT'S INSIDE (technical, in easy words):
- class IntelligenceScheduler(runtime): the background collector.
  .run_cycle() -> dict: reset Gemini budget -> new items from every source -> older history pages ->
    re-check old rejections -> backfill Gemini extraction / embeddings -> update campaigns and trends.
  .run_history() -> list[dict]: collects older pages for sources that support history.
  .update_campaigns() -> dict: merges similar campaigns, updates trend status, then stores a trend report.
  .store_trend_report() -> dict: build_report + TrendSnapshot row (Milestone 2; served by GET /support/trends).
  .run_forever(stop): run_cycle every INTEL_COLLECTION_INTERVAL_MINUTES.
- status_report(runtime) -> dict: counts + monitoring stats (used by GET /intel/status and 'status').
- main(argv): command line: python -m app.intelligence.worker
  init-db | collect [--source] | run | history [--source --pages --restart] | reprocess [--limit --dry-run]
  | trends | warmup | status | explain "text".

Continuous Scam Intelligence collection: scheduler + command line.

Run as its own process (recommended; independent of WhatsApp traffic):

    python -m app.intelligence.worker init-db          # create tables / pgvector extension / indexes
    python -m app.intelligence.worker collect          # one collection cycle over all sources, then exit
    python -m app.intelligence.worker collect --source rbi_press_releases
    python -m app.intelligence.worker run              # loop forever (every INTEL_COLLECTION_INTERVAL_MINUTES)
    python -m app.intelligence.worker trends           # recompute campaign statuses and merges + store a trend report
    python -m app.intelligence.worker warmup           # download/load the embedding model
    python -m app.intelligence.worker status           # sources, checkpoints, counts, rejections, runs (JSON)
    python -m app.intelligence.worker history [--source KEY] [--pages N] [--restart]   # older advisories now
    python -m app.intelligence.worker reprocess [--source KEY] [--limit N] [--dry-run] # re-check rejected records
    python -m app.intelligence.worker explain "message text"                          # why reports match or not

Or set INTEL_SCHEDULER_ENABLED=true to run the same loop in a background thread of the API process.

A cycle: each due source -> IngestionPipeline (incremental); then, for sources that can list older reports,
up to INTEL_HISTORY_PAGES_PER_CYCLE pages of history (resumable cursor); then re-evaluation of records rejected
by an older relevance filter (INTEL_REPROCESS_PER_CYCLE); then backfill (Gemini re-extraction, missing
embeddings); then campaign merge + status update. Gemini extraction calls are capped per cycle
(INTEL_GEMINI_MAX_CALLS_PER_CYCLE). Failing sources back off exponentially (up to 8 intervals).
"""

from __future__ import annotations

import argparse
import json
import logging
import threading
from datetime import timedelta

from app.config import Settings, get_settings
from app.db.models import as_utc, utcnow
from app.db.repositories import CampaignRepository, IndicatorRepository, IntelRecordRepository, ObservationRepository, SourceRepository
from app.intelligence.collectors.base import Collector
from app.intelligence.collectors.registry import DEFINITIONS, UNAVAILABLE_SOURCES, build_collectors
from app.intelligence.monitoring import explain_match, record_statistics, run_statistics
from app.intelligence.extraction import IntelExtractor
from app.intelligence.pipeline import IngestionPipeline
from app.intelligence.runtime import IntelligenceRuntime, build_runtime

logger = logging.getLogger(__name__)


class IntelligenceScheduler:
    def __init__(self, runtime: IntelligenceRuntime, collectors: list[Collector] | None = None) -> None:
        if runtime.db is None or runtime.tracker is None:
            raise RuntimeError(f"intelligence database unavailable: {runtime.db_error}")
        self.runtime = runtime
        self.settings: Settings = runtime.settings
        self.collectors = collectors if collectors is not None else build_collectors(self.settings)
        self.pipeline = IngestionPipeline(
            runtime.db,
            self.settings,
            extractor=IntelExtractor(self.settings, runtime.gemini),
            embedder=runtime.embedder,
            tracker=runtime.tracker,
        )

    def _due(self, collector: Collector) -> bool:
        with self.runtime.db.session() as s:  # type: ignore[union-attr]
            source = SourceRepository(s).get_by_key(collector.key)
            if source is None or source.last_checked_at is None:
                return True
            interval = timedelta(minutes=self.settings.intel_collection_interval_minutes)
            if source.consecutive_failures:
                interval *= min(8, 2 ** (source.consecutive_failures - 1))
            return utcnow() - as_utc(source.last_checked_at) >= interval * 0.95

    def run_cycle(self, *, force: bool = False) -> dict:
        self.pipeline.extractor.reset_budget()
        summary: dict = {"sources": [], "history": [], "started_at": utcnow().isoformat()}
        for collector in self.collectors:
            if not force and not self._due(collector):
                summary["sources"].append({"source": collector.key, "status": "skipped_not_due"})
                continue
            stats = self.pipeline.run_collector(collector)
            summary["sources"].append(stats.__dict__)
        if self.settings.intel_history_enabled:
            summary["history"] = self.run_history()
        if self.settings.intel_reprocess_per_cycle > 0:
            try:
                summary["reprocess"] = self.pipeline.reprocess(limit=self.settings.intel_reprocess_per_cycle)
            except Exception as exc:  # noqa: BLE001
                logger.exception("reprocess_failed")
                summary["reprocess"] = {"error": type(exc).__name__}
        try:
            summary["backfill"] = self.pipeline.backfill()
        except Exception as exc:  # noqa: BLE001
            logger.exception("backfill_failed")
            summary["backfill"] = {"error": type(exc).__name__}
        summary["gemini_extraction_calls"] = self.pipeline.extractor.gemini_calls
        summary["campaigns"] = self.update_campaigns()
        summary["finished_at"] = utcnow().isoformat()
        return summary

    def run_history(self, *, pages: int | None = None, restart: bool = False) -> list[dict]:
        """One history step per source that supports it (each source independently; failures are isolated)."""
        out: list[dict] = []
        for collector in self.collectors:
            try:
                stats = self.pipeline.run_history(
                    collector, max_pages=pages or self.settings.intel_history_pages_per_cycle, restart=restart
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("history_failed source=%s", collector.key)
                out.append({"source": collector.key, "status": "failed", "error": type(exc).__name__})
                continue
            if stats is not None:
                out.append(stats.__dict__)
        return out

    def update_campaigns(self) -> dict:
        try:
            with self.runtime.db.session() as s:  # type: ignore[union-attr]
                merged = self.runtime.tracker.merge_similar(s)  # type: ignore[union-attr]
                statuses = self.runtime.tracker.trends.update_all(s)  # type: ignore[union-attr]
            report = self.store_trend_report()
            return {"merged": merged, "statuses": statuses, "trend_report": report}
        except Exception as exc:  # noqa: BLE001
            logger.exception("campaign_update_failed")
            return {"error": type(exc).__name__}

    def store_trend_report(self) -> dict:
        """Milestone 2: compute the trend report (trend_detector.build_report) and store it as a TrendSnapshot."""
        from app.intelligence.trend_detector import build_report, save_snapshot

        try:
            with self.runtime.db.session() as s:  # type: ignore[union-attr]
                report = build_report(s, self.settings)
                snap = save_snapshot(s, report)
                return {"snapshot_id": snap.id, "items_total": report["items_total"], "data_sufficient": report["data_sufficient"]}
        except Exception as exc:  # noqa: BLE001
            logger.exception("trend_report_failed")
            return {"error": type(exc).__name__}

    def run_forever(self, stop: threading.Event) -> None:
        logger.info("intel_scheduler_started sources=%s interval_min=%s", [c.key for c in self.collectors], self.settings.intel_collection_interval_minutes)
        while not stop.is_set():
            try:
                self.run_cycle()
            except Exception:  # noqa: BLE001 - the loop must survive anything
                logger.exception("intel_cycle_failed")
            # Wake up regularly so each source's own schedule and back-off are honoured.
            stop.wait(timeout=min(900, self.settings.intel_collection_interval_minutes * 60))
        logger.info("intel_scheduler_stopped")


def start_background_scheduler(runtime: IntelligenceRuntime) -> tuple[threading.Thread, threading.Event] | None:
    """Used by the API lifespan when INTEL_SCHEDULER_ENABLED=true."""
    try:
        scheduler = IntelligenceScheduler(runtime)
    except RuntimeError as exc:
        logger.warning("intel_scheduler_not_started reason=%s", exc)
        return None
    stop = threading.Event()
    thread = threading.Thread(target=scheduler.run_forever, args=(stop,), name="intel-scheduler", daemon=True)
    thread.start()
    return thread, stop


def status_report(runtime: IntelligenceRuntime) -> dict:
    report: dict = {
        "database": {"configured": runtime.db is not None, "error": runtime.db_error},
        "embeddings": {
            "enabled": runtime.embedder.enabled,
            "model": runtime.embedder.model_name,
            "available": runtime.embedder.available,
            "last_error": runtime.embedder.last_error,
        },
        "gemini_configured": runtime.gemini.available,
        "unavailable_sources": UNAVAILABLE_SOURCES,
    }
    if runtime.db is None:
        return report
    report["database"].update({"dialect": runtime.db.dialect, "pgvector": runtime.db.vector_enabled, "reachable": runtime.db.ping()})
    if not report["database"]["reachable"]:
        return report
    with runtime.db.session() as s:
        report["sources"] = [
            {
                "key": src.key,
                "name": src.name,
                "verification_status": src.verification_status,
                "last_checked_at": src.last_checked_at.isoformat() if src.last_checked_at else None,
                "last_success_at": src.last_success_at.isoformat() if src.last_success_at else None,
                "last_status": src.last_status,
                "last_error": src.last_error,
                "consecutive_failures": src.consecutive_failures,
                "items_collected": src.items_collected,
                "has_etag": bool(src.etag),
                "has_last_modified": bool(src.last_modified),
                "history": {
                    "supported": bool(DEFINITIONS.get(src.key) and DEFINITIONS[src.key].supports_history),
                    "complete": bool(src.history_complete),
                    "cursor": src.history_cursor,
                    "last_run_at": src.history_last_run_at.isoformat() if src.history_last_run_at else None,
                },
            }
            for src in SourceRepository(s).list_all()
        ]
        report.update(record_statistics(s))
        report.update(run_statistics(s))
        report["indicators"] = IndicatorRepository(s).count()
        report["user_observations"] = ObservationRepository(s).count()
        report["campaigns_by_status"] = CampaignRepository(s).count_by_status()
        report["category_trends"] = runtime.tracker.trends.category_trends(s) if runtime.tracker else []
    return report


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="python -m app.intelligence.worker", description="Scam Intelligence Platform worker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db")
    collect = sub.add_parser("collect")
    collect.add_argument("--source", action="append", help="source key (repeatable); default: all")
    sub.add_parser("run")
    sub.add_parser("trends")
    sub.add_parser("warmup")
    sub.add_parser("status")
    history = sub.add_parser("history", help="collect older reports now (resumes from the saved cursor)")
    history.add_argument("--source", action="append", help="source key (repeatable); default: all that support history")
    history.add_argument("--pages", type=int, default=None, help="pages per source (default INTEL_HISTORY_PAGES_PER_CYCLE)")
    history.add_argument("--restart", action="store_true", help="start the history walk again from the newest page")
    reprocess = sub.add_parser("reprocess", help="re-evaluate records rejected by an older relevance filter")
    reprocess.add_argument("--source", default=None)
    reprocess.add_argument("--limit", type=int, default=200)
    reprocess.add_argument("--dry-run", action="store_true", help="keyword stage only, no writes, no Gemini calls")
    explain = sub.add_parser("explain", help="show how a message is matched against stored intelligence (read-only)")
    explain.add_argument("text")
    args = parser.parse_args(argv)

    settings = get_settings()
    runtime = build_runtime(settings)

    if args.command == "warmup":
        ok = runtime.embedder.embed_one("warm-up") is not None
        print(json.dumps({"embedding_model": runtime.embedder.model_name, "loaded": ok, "error": runtime.embedder.last_error}))
        return 0 if ok else 1
    if args.command == "status":
        print(json.dumps(status_report(runtime), indent=2, default=str))
        return 0
    if runtime.db is None:
        print(json.dumps({"error": f"database unavailable: {runtime.db_error}. Set DATABASE_URL in .env."}))
        return 2
    if args.command == "init-db":
        runtime.db.init_schema()
        print(json.dumps({"initialized": True, "dialect": runtime.db.dialect, "pgvector": runtime.db.vector_enabled}))
        return 0

    collectors = build_collectors(settings)
    if args.command in ("collect", "history") and args.source:
        wanted = set(args.source)
        collectors = [c for c in collectors if c.key in wanted]
        unknown = wanted - {c.key for c in collectors}
        if unknown:
            print(json.dumps({"error": f"unknown source(s): {sorted(unknown)}"}))
            return 2
    scheduler = IntelligenceScheduler(runtime, collectors)
    if args.command == "collect":
        print(json.dumps(scheduler.run_cycle(force=True), indent=2, default=str))
        return 0
    if args.command == "history":
        print(json.dumps(scheduler.run_history(pages=args.pages, restart=args.restart), indent=2, default=str))
        return 0
    if args.command == "reprocess":
        scheduler.pipeline.extractor.reset_budget()
        print(json.dumps(scheduler.pipeline.reprocess(limit=args.limit, source_key=args.source, dry_run=args.dry_run), indent=2, default=str))
        return 0
    if args.command == "explain":
        print(json.dumps(explain_match(runtime, args.text), indent=2, default=str, ensure_ascii=False))
        return 0
    if args.command == "trends":
        print(json.dumps(scheduler.update_campaigns(), indent=2))
        return 0
    if args.command == "run":
        stop = threading.Event()
        try:
            scheduler.run_forever(stop)
        except KeyboardInterrupt:
            stop.set()
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
