"""IN SIMPLE WORDS:
Ready-made database questions and updates used by the rest of the code, for example 'is this report
already stored?', 'which reports still need Gemini?', 'count distinct people who reported this'.
FLOW: code asks a question -> repository runs the SQL query -> rows back as Python objects
WHAT'S INSIDE (technical, in easy words):
- Small helper classes that run the SQL queries, one per table:
  SourceRepository: get_by_key, list_all, ensure (create if missing), record_check.
  IntelRecordRepository: get_by_external, fingerprint_exists (duplicate check), add,
    needing_extraction (records still waiting for Gemini), missing_embeddings, count_by_status.
  IndicatorRepository: add, find_matches (exact URL/phone/UPI lookups), for_observation, count.
  ObservationRepository: by_fingerprint, by_template, add, register_submitter, count.
  CampaignRepository: get, live, add, link, counts, activity_times, move_links (merge), count_by_status.

Repositories: the only place that issues ORM queries for the intelligence tables (search SQL lives in
app/intelligence/search.py because it is dialect-specific). Each repository wraps one Session."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    CampaignObservation,
    IntelligenceSource,
    ObservationReport,
    ScamCampaign,
    ScamIntelRecord,
    SuspiciousIndicator,
    UserObservation,
    utcnow,
)

RELEVANT_STATUSES = ("extracted", "rules_extracted")


class SourceRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def get_by_key(self, key: str) -> IntelligenceSource | None:
        return self.s.scalar(select(IntelligenceSource).where(IntelligenceSource.key == key))

    def list_all(self) -> list[IntelligenceSource]:
        return list(self.s.scalars(select(IntelligenceSource).order_by(IntelligenceSource.key)))

    def ensure(self, *, key: str, **fields) -> IntelligenceSource:
        """Create the source row if missing; refresh descriptive fields (never the checkpoint)."""
        source = self.get_by_key(key)
        if source is None:
            source = IntelligenceSource(key=key, **fields)
            self.s.add(source)
            self.s.flush()
        else:
            for name, value in fields.items():
                setattr(source, name, value)
        return source

    def record_check(
        self,
        source: IntelligenceSource,
        *,
        status: str,
        ok: bool,
        error: str | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        new_items: int = 0,
    ) -> None:
        now = utcnow()
        source.last_checked_at = now
        source.last_status = status[:40]
        if ok:
            source.last_success_at = now
            source.consecutive_failures = 0
            source.last_error = None
            if etag is not None:
                source.etag = etag[:300]
            if last_modified is not None:
                source.last_modified = last_modified[:100]
            source.items_collected = (source.items_collected or 0) + new_items
        else:
            source.consecutive_failures = (source.consecutive_failures or 0) + 1
            source.last_error = (error or status)[:500]


class IntelRecordRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def get_by_external(self, source_id: int, external_id: str) -> ScamIntelRecord | None:
        return self.s.scalar(
            select(ScamIntelRecord).where(ScamIntelRecord.source_id == source_id, ScamIntelRecord.external_id == external_id)
        )

    def fingerprint_exists(self, fingerprint: str) -> bool:
        return self.s.scalar(select(func.count()).where(ScamIntelRecord.content_fingerprint == fingerprint)) > 0

    def add(self, record: ScamIntelRecord) -> ScamIntelRecord:
        self.s.add(record)
        self.s.flush()
        return record

    def needing_extraction(self, limit: int) -> list[ScamIntelRecord]:
        """Relevant records extracted by rules only (Gemini unavailable or over budget), never extracted, or
        extracted before extraction v2 (no impersonated_entities yet: the column is NULL only on those rows)."""
        stmt = (
            select(ScamIntelRecord)
            .where(
                or_(
                    ScamIntelRecord.status.in_(("pending_extraction", "rules_extracted")),
                    (ScamIntelRecord.status == "extracted") & ScamIntelRecord.impersonated_entities.is_(None),
                )
            )
            .order_by(
                (ScamIntelRecord.status == "extracted").asc(),  # rules-only first, then legacy upgrades
                ScamIntelRecord.published_at.desc().nullslast(),
                ScamIntelRecord.id.desc(),
            )
            .limit(limit)
        )
        return list(self.s.scalars(stmt))

    def missing_embeddings(self, limit: int) -> list[ScamIntelRecord]:
        stmt = (
            select(ScamIntelRecord)
            .where(ScamIntelRecord.status.in_(RELEVANT_STATUSES), ScamIntelRecord.embedding.is_(None))
            .limit(limit)
        )
        return list(self.s.scalars(stmt))

    def get_many(self, ids: Iterable[int]) -> dict[int, ScamIntelRecord]:
        ids = list(set(ids))
        if not ids:
            return {}
        return {r.id: r for r in self.s.scalars(select(ScamIntelRecord).where(ScamIntelRecord.id.in_(ids)))}

    def count_relevant(self) -> int:
        return self.s.scalar(select(func.count()).where(ScamIntelRecord.status.in_(RELEVANT_STATUSES))) or 0

    def count_by_status(self) -> dict[str, int]:
        rows = self.s.execute(select(ScamIntelRecord.status, func.count()).group_by(ScamIntelRecord.status))
        return {status: count for status, count in rows}


class IndicatorRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def _exists(self, kind: str, normalized: str, record_id: int | None, observation_id: int | None) -> SuspiciousIndicator | None:
        stmt = select(SuspiciousIndicator).where(
            SuspiciousIndicator.kind == kind,
            SuspiciousIndicator.normalized_value == normalized,
            SuspiciousIndicator.record_id.is_(None) if record_id is None else SuspiciousIndicator.record_id == record_id,
            SuspiciousIndicator.observation_id.is_(None)
            if observation_id is None
            else SuspiciousIndicator.observation_id == observation_id,
        )
        return self.s.scalar(stmt)

    def add(
        self,
        *,
        kind: str,
        value: str,
        normalized: str,
        origin: str,
        record_id: int | None = None,
        observation_id: int | None = None,
    ) -> None:
        existing = self._exists(kind, normalized, record_id, observation_id)
        if existing is not None:
            existing.last_seen = utcnow()
            return
        self.s.add(
            SuspiciousIndicator(
                kind=kind,
                value=value[:300],
                normalized_value=normalized[:300],
                origin=origin,
                record_id=record_id,
                observation_id=observation_id,
            )
        )

    def find_matches(self, pairs: Iterable[tuple[str, str]], limit: int = 50) -> list[SuspiciousIndicator]:
        pairs = list(set(pairs))
        if not pairs:
            return []
        conditions = [
            (SuspiciousIndicator.kind == kind) & (SuspiciousIndicator.normalized_value == normalized) for kind, normalized in pairs
        ]
        return list(self.s.scalars(select(SuspiciousIndicator).where(or_(*conditions)).limit(limit)))

    def for_observation(self, observation_id: int) -> list[SuspiciousIndicator]:
        return list(self.s.scalars(select(SuspiciousIndicator).where(SuspiciousIndicator.observation_id == observation_id)))

    def count(self) -> int:
        return self.s.scalar(select(func.count()).select_from(SuspiciousIndicator)) or 0


class ObservationRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def by_fingerprint(self, fingerprint: str) -> UserObservation | None:
        return self.s.scalar(select(UserObservation).where(UserObservation.fingerprint == fingerprint))

    def by_template(self, template_hash: str, limit: int = 20) -> list[UserObservation]:
        stmt = select(UserObservation).where(UserObservation.template_hash == template_hash).limit(limit)
        return list(self.s.scalars(stmt))

    def add(self, observation: UserObservation) -> UserObservation:
        self.s.add(observation)
        self.s.flush()
        return observation

    def register_submitter(self, observation: UserObservation, submitter_hash: str | None) -> bool:
        """Count a submission. Returns True if this submitter is new for the observation.
        Repeated forwards by the same person only bump `times`, never the distinct counts."""
        observation.submission_count = (observation.submission_count or 0) + 1
        observation.last_seen = utcnow()
        if not submitter_hash:
            return False
        report = self.s.scalar(
            select(ObservationReport).where(
                ObservationReport.observation_id == observation.id, ObservationReport.submitter_hash == submitter_hash
            )
        )
        if report is not None:
            report.times += 1
            report.last_submitted_at = utcnow()
            return False
        self.s.add(ObservationReport(observation_id=observation.id, submitter_hash=submitter_hash))
        observation.distinct_submitters = (observation.distinct_submitters or 0) + 1
        return True

    def get_many(self, ids: Iterable[int]) -> dict[int, UserObservation]:
        ids = list(set(ids))
        if not ids:
            return {}
        return {o.id: o for o in self.s.scalars(select(UserObservation).where(UserObservation.id.in_(ids)))}

    def count(self) -> int:
        return self.s.scalar(select(func.count()).select_from(UserObservation)) or 0


class CampaignRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def get(self, campaign_id: int) -> ScamCampaign | None:
        return self.s.get(ScamCampaign, campaign_id)

    def live(self, limit: int = 2000) -> list[ScamCampaign]:
        stmt = (
            select(ScamCampaign)
            .where(ScamCampaign.merged_into_id.is_(None))
            .order_by(ScamCampaign.last_observed.desc().nullslast())
            .limit(limit)
        )
        return list(self.s.scalars(stmt))

    def add(self, campaign: ScamCampaign) -> ScamCampaign:
        self.s.add(campaign)
        self.s.flush()
        return campaign

    def link(
        self,
        campaign: ScamCampaign,
        *,
        observation_id: int | None = None,
        record_id: int | None = None,
        similarity: float | None = None,
        method: str,
    ) -> bool:
        """Create a link once. Returns False if it already existed (no double counting)."""
        stmt = select(CampaignObservation).where(CampaignObservation.campaign_id == campaign.id)
        stmt = stmt.where(
            CampaignObservation.observation_id == observation_id if observation_id is not None else CampaignObservation.record_id == record_id
        )
        if self.s.scalar(stmt) is not None:
            return False
        self.s.add(
            CampaignObservation(
                campaign_id=campaign.id, observation_id=observation_id, record_id=record_id, similarity=similarity, method=method
            )
        )
        self.s.flush()
        return True

    def campaign_for_observation(self, observation_id: int) -> int | None:
        return self.s.scalar(
            select(CampaignObservation.campaign_id)
            .join(ScamCampaign, ScamCampaign.id == CampaignObservation.campaign_id)
            .where(CampaignObservation.observation_id == observation_id, ScamCampaign.merged_into_id.is_(None))
        )

    def campaigns_for(self, *, observation_ids: Iterable[int] = (), record_ids: Iterable[int] = ()) -> dict[int, set[tuple[str, int]]]:
        """campaign_id -> {("observation"|"record", id)} for the given members."""
        obs, recs = list(set(observation_ids)), list(set(record_ids))
        if not obs and not recs:
            return {}
        conditions = []
        if obs:
            conditions.append(CampaignObservation.observation_id.in_(obs))
        if recs:
            conditions.append(CampaignObservation.record_id.in_(recs))
        out: dict[int, set[tuple[str, int]]] = {}
        for link in self.s.scalars(select(CampaignObservation).where(or_(*conditions))):
            member = ("observation", link.observation_id) if link.observation_id else ("record", link.record_id)
            out.setdefault(link.campaign_id, set()).add(member)  # type: ignore[arg-type]
        return out

    def get_many(self, ids: Iterable[int]) -> dict[int, ScamCampaign]:
        ids = list(set(ids))
        if not ids:
            return {}
        return {c.id: c for c in self.s.scalars(select(ScamCampaign).where(ScamCampaign.id.in_(ids)))}

    def counts(self, campaign_id: int) -> tuple[int, int, int]:
        """(distinct observations, distinct hashed submitters, official records) linked to a campaign."""
        observations = self.s.scalar(
            select(func.count(func.distinct(CampaignObservation.observation_id))).where(
                CampaignObservation.campaign_id == campaign_id, CampaignObservation.observation_id.is_not(None)
            )
        )
        submitters = self.s.scalar(
            select(func.count(func.distinct(ObservationReport.submitter_hash)))
            .join(CampaignObservation, CampaignObservation.observation_id == ObservationReport.observation_id)
            .where(CampaignObservation.campaign_id == campaign_id)
        )
        records = self.s.scalar(
            select(func.count(func.distinct(CampaignObservation.record_id))).where(
                CampaignObservation.campaign_id == campaign_id, CampaignObservation.record_id.is_not(None)
            )
        )
        return int(observations or 0), int(submitters or 0), int(records or 0)

    def activity_times(self, campaign_id: int) -> list[datetime]:
        """One timestamp per distinct observation (its first sighting) and per distinct additional submitter.
        Repeated forwards by the same submitter are not events."""
        obs_rows = self.s.execute(
            select(UserObservation.id, UserObservation.first_seen)
            .join(CampaignObservation, CampaignObservation.observation_id == UserObservation.id)
            .where(CampaignObservation.campaign_id == campaign_id)
        ).all()
        reporter_rows = self.s.execute(
            select(ObservationReport.observation_id, ObservationReport.first_submitted_at)
            .join(CampaignObservation, CampaignObservation.observation_id == ObservationReport.observation_id)
            .where(CampaignObservation.campaign_id == campaign_id)
        ).all()
        by_obs: dict[int, list[datetime]] = {}
        for obs_id, when in reporter_rows:
            by_obs.setdefault(obs_id, []).append(when)
        times: list[datetime] = []
        for obs_id, first_seen in obs_rows:
            times.extend(by_obs.get(obs_id) or [first_seen])  # anonymous submissions count once
        return times

    def move_links(self, source_id: int, target_id: int) -> None:
        for link in self.s.scalars(select(CampaignObservation).where(CampaignObservation.campaign_id == source_id)):
            duplicate = self.s.scalar(
                select(CampaignObservation).where(
                    CampaignObservation.campaign_id == target_id,
                    (CampaignObservation.observation_id == link.observation_id)
                    if link.observation_id is not None
                    else (CampaignObservation.record_id == link.record_id),
                )
            )
            if duplicate is not None:
                self.s.delete(link)
            else:
                link.campaign_id = target_id
        self.s.flush()

    def count_by_status(self) -> dict[str, int]:
        rows = self.s.execute(
            select(ScamCampaign.status, func.count()).where(ScamCampaign.merged_into_id.is_(None)).group_by(ScamCampaign.status)
        )
        return {status: count for status, count in rows}
