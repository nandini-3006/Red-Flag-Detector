"""IN SIMPLE WORDS:
Gives each campaign a status: unverified (only one report), emerging (new), active (still being
reported) or declining, and counts scams per category. Milestone 2 adds a full trend report: which scam
types, tactics, impersonated organisations and repeated phone numbers / links keep appearing, whether they
are rising or falling, and whether there is enough data to say so at all.
FLOW: campaign activity dates -> rules -> status; all campaigns -> trends per category
      intel records + user observations + indicators -> build_report -> TrendSnapshot row -> GET /support/trends
WHAT'S INSIDE (technical, in easy words):
- classify(times) -> 'unverified' | 'emerging' | 'active' | 'declining': campaign status from report times
  (RECENT_DAYS vs BASELINE_DAYS windows).
- class TrendDetector: .update_campaign(session, c) -> status, .update_all(session) -> counts per status,
  .category_trends(session) -> list[dict] (which scam types are rising).
- classify_pattern(recent, baseline, distinct, ...) -> insufficient_data | isolated | emerging | rising |
  stable | declining (Milestone 2; deterministic, never "rising" from too little data).
- build_report(session, settings) -> dict: categories / tactics / impersonated organisations / repeated
  indicators, each split by source reliability (official, news, user_reported), weekly counts and
  data-sufficiency notes. save_snapshot / latest_snapshot persist it in trend_snapshots.
  Called by: worker (`trends` command and after campaign updates) and routes/support.py GET /trends.

Campaign status and category trends.

Activity events are counted once per distinct observation and once per additional distinct (hashed)
submitter. Repeated forwards by the same person are not events, so they cannot inflate a trend.

Status rules (deterministic):
  unverified  fewer than 2 activity events and no official corroboration: one report is not a campaign
  emerging    first observed within the last 14 days
  active      at least 1 event in the last 7 days and the weekly rate is not falling below half the
              previous 3-week average
  declining   otherwise (activity slowed or stopped)

Status describes activity only. Whether a campaign is officially confirmed is a separate flag
(`officially_corroborated`), set only when an official advisory is linked to it.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    IntelligenceSource,
    ScamCampaign,
    ScamIntelRecord,
    SuspiciousIndicator,
    TrendSnapshot,
    UserObservation,
    as_utc,
    utcnow,
)
from app.db.repositories import CampaignRepository

logger = logging.getLogger(__name__)

RECENT_DAYS = 7
BASELINE_DAYS = 21
EMERGING_DAYS = 14


def classify(
    times: list[datetime],
    *,
    first_observed: datetime | None,
    corroborated: bool,
    now: datetime,
) -> str:
    events = [t for t in (as_utc(x) for x in times) if t is not None]
    if len(events) < 2 and not corroborated:
        return "unverified"
    first = as_utc(first_observed) or (min(events) if events else None)
    if first is not None and first >= now - timedelta(days=EMERGING_DAYS):
        return "emerging"
    recent = sum(1 for t in events if t >= now - timedelta(days=RECENT_DAYS))
    previous = sum(1 for t in events if now - timedelta(days=RECENT_DAYS + BASELINE_DAYS) <= t < now - timedelta(days=RECENT_DAYS))
    weekly_baseline = previous / (BASELINE_DAYS / RECENT_DAYS)
    if recent >= 1 and recent >= 0.5 * weekly_baseline:
        return "active"
    return "declining"


class TrendDetector:
    def __init__(self, now: Callable[[], datetime] = utcnow) -> None:
        self._now = now

    def update_campaign(self, session: Session, campaign: ScamCampaign) -> str:
        times = CampaignRepository(session).activity_times(campaign.id)
        status = classify(
            times,
            first_observed=campaign.first_observed,
            corroborated=campaign.officially_corroborated,
            now=self._now(),
        )
        if status != campaign.status:
            campaign.status = status
            campaign.status_updated_at = self._now()
        return status

    def update_all(self, session: Session) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for campaign in CampaignRepository(session).live():
            counts[self.update_campaign(session, campaign)] += 1
        logger.info("campaign_statuses_updated %s", dict(counts))
        return dict(counts)

    def category_trends(self, session: Session) -> list[dict]:
        """Distinct user observations per category: last 7 days vs the weekly average of the 3 weeks before."""
        now = self._now()
        start = now - timedelta(days=RECENT_DAYS + BASELINE_DAYS)
        rows = session.execute(
            select(UserObservation.scam_category, UserObservation.first_seen).where(UserObservation.first_seen >= start)
        ).all()
        recent: Counter[str] = Counter()
        previous: Counter[str] = Counter()
        for category, seen in rows:
            seen = as_utc(seen)
            if seen >= now - timedelta(days=RECENT_DAYS):
                recent[category] += 1
            else:
                previous[category] += 1
        out = []
        for category in set(recent) | set(previous):
            baseline = previous[category] / (BASELINE_DAYS / RECENT_DAYS)
            out.append(
                {
                    "scam_category": category,
                    "last_7_days": recent[category],
                    "weekly_baseline": round(baseline, 2),
                    "rising": recent[category] >= 2 and recent[category] > 1.5 * baseline,
                }
            )
        return sorted(out, key=lambda d: d["last_7_days"], reverse=True)



# ---------------------------------------------------------------- Milestone 2: trend report

REPORT_VERSION = 1
_RELEVANT_RECORD_STATUSES = ("extracted", "rules_extracted")
_TOP_N = 15


def classify_pattern(recent: int, baseline: int, distinct: int, *, recent_days: int, baseline_days: int, min_items: int) -> str:
    """Deterministic label for one pattern (a category, tactic, organisation or indicator).

    recent / baseline: distinct items in the recent window and in the baseline window before it.
    distinct: distinct items in both windows together (repeated forwards of one message count once).
    """
    total = recent + baseline
    if distinct <= 1:
        return "isolated"  # one report / one advisory: a lead, not a trend
    if total < min_items:
        return "insufficient_data"
    expected = baseline * (recent_days / baseline_days) if baseline_days else 0.0
    if baseline == 0:
        return "emerging" if recent >= min_items else "insufficient_data"
    if recent >= 2 and recent >= 1.5 * expected:
        return "rising"
    if recent <= 0.5 * expected:
        return "declining"
    return "stable"


def _canonical_entity(name: str) -> str:
    from app.services.industry_classifier import detect_impersonated_entities

    found = detect_impersonated_entities(name or "")
    return found[0] if found else " ".join((name or "").split())[:80]


class _Tally:
    """Counts distinct items per pattern key, per window and per source tier."""

    def __init__(self) -> None:
        self.items: dict[str, set[str]] = {}
        self.recent: dict[str, set[str]] = {}
        self.tiers: dict[str, Counter[str]] = {}
        self.last_seen: dict[str, datetime] = {}

    def add(self, key: str, item: str, tier: str, when: datetime, is_recent: bool) -> None:
        if not key:
            return
        if item in self.items.setdefault(key, set()):
            return
        self.items[key].add(item)
        if is_recent:
            self.recent.setdefault(key, set()).add(item)
        self.tiers.setdefault(key, Counter())[tier] += 1
        if key not in self.last_seen or when > self.last_seen[key]:
            self.last_seen[key] = when

    def rows(self, *, recent_days: int, baseline_days: int, min_items: int, label: str) -> list[dict]:
        out = []
        for key, items in self.items.items():
            recent = len(self.recent.get(key, ()))
            baseline = len(items) - recent
            tiers = self.tiers[key]
            out.append(
                {
                    label: key,
                    "recent": recent,
                    "baseline": baseline,
                    "distinct_items": len(items),
                    "by_source": dict(sorted(tiers.items())),
                    "user_reported_only": set(tiers) == {"user_reported"},
                    "officially_documented": tiers.get("official", 0) > 0,
                    "trend": classify_pattern(
                        recent, baseline, len(items), recent_days=recent_days, baseline_days=baseline_days, min_items=min_items
                    ),
                    "last_seen": self.last_seen[key].isoformat(),
                }
            )
        out.sort(key=lambda r: (-r["distinct_items"], -r["recent"], r[label]))
        return out[:_TOP_N]


def build_report(session: Session, settings=None, *, now: datetime | None = None) -> dict:
    """Trend report over intel records (official + news) and user observations. Read-only."""
    recent_days = int(getattr(settings, "trend_recent_days", 30) or 30)
    baseline_days = int(getattr(settings, "trend_baseline_days", 90) or 90)
    min_items = int(getattr(settings, "trend_min_items", 3) or 3)
    now = as_utc(now) or utcnow()
    recent_start = now - timedelta(days=recent_days)
    start = recent_start - timedelta(days=baseline_days)

    categories, tactics, entities = _Tally(), _Tally(), _Tally()
    weekly: Counter[str] = Counter()
    counts: Counter[str] = Counter()
    undated = 0

    # Official advisories and news reports (only fraud-related, extracted records).
    rows = session.execute(
        select(ScamIntelRecord, IntelligenceSource.verification_status)
        .join(IntelligenceSource, IntelligenceSource.id == ScamIntelRecord.source_id)
        .where(ScamIntelRecord.status.in_(_RELEVANT_RECORD_STATUSES), ScamIntelRecord.is_fraud_related.is_(True))
    ).all()
    for record, verification in rows:
        when = as_utc(record.published_at)
        if when is None:
            undated += 1
            continue  # collection time says when WE fetched it, not when the scam happened
        if not (start <= when <= now):
            continue
        tier = "official" if verification == "official" else "news"
        item = f"r{record.id}"
        is_recent = when >= recent_start
        counts[tier] += 1
        weekly[_week(when)] += 1
        categories.add(record.scam_category or "unknown", item, tier, when, is_recent)
        for t in set(record.tactics or []):
            tactics.add(t, item, tier, when, is_recent)
        for e in {_canonical_entity(x) for x in (record.impersonated_entities or [])}:
            entities.add(e, item, tier, when, is_recent)

    # User observations: unverified by definition; dated by first_seen.
    for obs in session.execute(select(UserObservation).where(UserObservation.first_seen >= start)).scalars():
        when = as_utc(obs.first_seen)
        if when > now:
            continue
        item = f"o{obs.id}"
        is_recent = when >= recent_start
        counts["user_reported"] += 1
        weekly[_week(when)] += 1
        categories.add(obs.scam_category or "unknown", item, "user_reported", when, is_recent)
        for t in set(obs.tactics or []):
            tactics.add(t, item, "user_reported", when, is_recent)
        for e in {_canonical_entity(x) for x in (obs.impersonated_entities or [])}:
            entities.add(e, item, "user_reported", when, is_recent)

    # Repeated indicators: the same phone / link / UPI id in at least two DIFFERENT records or observations.
    indicators = _Tally()
    # Links to the publishers themselves (cert-in.org.in advisories, gov.in, bank sites) are citations, not scam
    # indicators: skip official domains and the hosts of our own intelligence sources.
    from urllib.parse import urlsplit

    from app.intelligence.indicators import is_official_domain

    source_hosts = set()
    for home, feed in session.execute(select(IntelligenceSource.homepage_url, IntelligenceSource.feed_url)).all():
        for u in (home, feed):
            host = (urlsplit(u if "://" in (u or "") else f"//{u}").hostname or "").lower().removeprefix("www.")
            if host:
                source_hosts.add(host)

    def _publisher_link(kind: str, value: str) -> bool:
        if kind not in ("url", "domain"):
            return False
        host = (urlsplit(value if "://" in value else f"//{value}").hostname or "").lower().removeprefix("www.")
        return bool(host) and (host in source_hosts or is_official_domain(host))

    ind_rows = session.execute(
        select(SuspiciousIndicator).where(
            SuspiciousIndicator.last_seen >= start,
            or_(SuspiciousIndicator.record_id.is_not(None), SuspiciousIndicator.observation_id.is_not(None)),
        )
    ).scalars()
    for ind in ind_rows:
        if _publisher_link(ind.kind, ind.normalized_value or ""):
            continue
        when = as_utc(ind.last_seen)
        item = f"r{ind.record_id}" if ind.record_id is not None else f"o{ind.observation_id}"
        tier = {"official": "official", "news": "news"}.get(ind.origin, "user_reported")
        indicators.add(f"{ind.kind}:{ind.normalized_value}", item, tier, when, when >= recent_start)
    repeated = [r for r in indicators.rows(recent_days=recent_days, baseline_days=baseline_days, min_items=2, label="indicator") if r["distinct_items"] >= 2]

    total = sum(counts.values())
    kw = dict(recent_days=recent_days, baseline_days=baseline_days, min_items=min_items)
    cat_rows = categories.rows(label="scam_category", **kw)
    notes = []
    sufficient = total >= min_items * 3
    if not sufficient:
        notes.append(
            f"Only {total} dated items in the last {recent_days + baseline_days} days: too little data to call any "
            "pattern rising or declining. Treat every entry as a lead."
        )
    if undated:
        notes.append(f"{undated} intelligence records have no publication date and are excluded from time trends.")
    if counts["user_reported"] == 0:
        notes.append("No user-reported observations in the window: trends reflect published advisories and news only.")
    notes.append("User-reported patterns are unverified until an official advisory documents them.")

    return {
        "version": REPORT_VERSION,
        "generated_at": now.isoformat(),
        "window": {
            "recent_days": recent_days,
            "baseline_days": baseline_days,
            "recent_start": recent_start.isoformat(),
            "baseline_start": start.isoformat(),
            "min_items": min_items,
        },
        "data_sufficient": sufficient,
        "items_in_window": dict(sorted(counts.items())),
        "items_total": total,
        "weekly_counts": dict(sorted(weekly.items())),
        "categories": cat_rows,
        "tactics": tactics.rows(label="tactic", **kw),
        "impersonated_organisations": entities.rows(label="organisation", **kw),
        "repeated_indicators": repeated,
        "emerging": [r["scam_category"] for r in cat_rows if r["trend"] in ("emerging", "rising")],
        "isolated_categories": [r["scam_category"] for r in cat_rows if r["trend"] == "isolated"],
        "notes": notes,
    }


def _week(when: datetime) -> str:
    iso = when.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def save_snapshot(session: Session, report: dict) -> TrendSnapshot:
    snap = TrendSnapshot(window=report.get("window", {}), report=report)
    session.add(snap)
    session.flush()
    return snap


def latest_snapshot(session: Session) -> TrendSnapshot | None:
    return session.execute(select(TrendSnapshot).order_by(TrendSnapshot.generated_at.desc(), TrendSnapshot.id.desc()).limit(1)).scalar_one_or_none()
