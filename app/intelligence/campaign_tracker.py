"""IN SIMPLE WORDS:
Keeps scam campaigns up to date: adds messages to campaigns, links official advisories that confirm a
campaign, recounts reporters and languages, and merges campaigns that turn out to be the same scam.
FLOW: message or advisory -> pick campaign -> link -> update counts -> merge similar campaigns
WHAT'S INSIDE (technical, in easy words):
- class CampaignTracker(db, settings, trends): manages ScamCampaign rows.
  .assign_observation(session, obs, indicator_keys) -> ScamCampaign: put a user report in a campaign (or new one).
  .refresh(session, campaign): recompute counts, languages, variations, indicators, status.
  .link_official_records / .corroborate_record -> int: link official advisories to campaigns.
  .merge_similar(session) -> int: merge near-identical campaigns.

Campaign tracking: assigns consented user observations to campaigns, keeps per-campaign statistics,
links official advisories that corroborate a campaign, and merges campaigns that converge.

Counting rules (anti-inflation):
- one observation = one distinct message (exact forwards are deduplicated before they get here)
- distinct_submitters = COUNT(DISTINCT salted submitter hash) across the campaign's observations
- officially_corroborated is set only when an official-source record is linked
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import ScamCampaign, ScamIntelRecord, UserObservation, as_utc, utcnow
from app.db.repositories import CampaignRepository, ObservationRepository
from app.db.session import Database
from app.intelligence.clustering import ClusterCandidate, choose_cluster, connected_groups, update_centroid
from app.intelligence.search import HybridSearcher
from app.intelligence.trend_detector import TrendDetector
from app.schemas.intelligence import VerificationStatus

logger = logging.getLogger(__name__)

MAX_VARIATIONS = 10
MAX_INDICATORS = 30


def _label(category: str, text: str) -> str:
    excerpt = " ".join(text.split())[:90]
    return f"{category.replace('_', ' ')}: {excerpt}"[:200]


class CampaignTracker:
    def __init__(self, db: Database, settings: Settings, trends: TrendDetector | None = None) -> None:
        self.db = db
        self.settings = settings
        self.searcher = HybridSearcher(db, settings)
        self.trends = trends or TrendDetector()

    def _candidates(self, session: Session) -> list[ClusterCandidate]:
        return [
            ClusterCandidate(c.id, c.centroid, c.scam_category, set(c.indicators or []), c.distinct_observations)
            for c in CampaignRepository(session).live()
        ]

    def assign_observation(self, session: Session, obs: UserObservation, indicator_keys: set[str]) -> ScamCampaign:
        repo = CampaignRepository(session)
        existing = repo.campaign_for_observation(obs.id)
        if existing is not None:
            campaign = repo.get(existing)
            assert campaign is not None
            return campaign

        assignment = None
        # Same template (only numbers / links differ) -> same campaign, no embedding needed.
        for other in ObservationRepository(session).by_template(obs.template_hash):
            if other.id != obs.id:
                cid = repo.campaign_for_observation(other.id)
                if cid is not None:
                    assignment = (cid, None, "template")
                    break
        if assignment is None:
            choice = choose_cluster(
                obs.embedding,
                obs.scam_category,
                indicator_keys,
                self._candidates(session),
                join=self.settings.campaign_join_similarity,
                related=self.settings.campaign_related_similarity,
            )
            if choice is not None:
                assignment = (choice.campaign_id, choice.similarity, choice.method)

        if assignment is None:
            campaign = repo.add(
                ScamCampaign(
                    label=_label(obs.scam_category, obs.redacted_text),
                    scam_category=obs.scam_category,
                    status="unverified",
                    first_observed=obs.first_seen,
                    last_observed=obs.first_seen,
                    languages=[],
                    variations=[],
                    indicators=[],
                )
            )
            method, similarity = "new", None
        else:
            campaign = repo.get(assignment[0])
            assert campaign is not None
            similarity, method = assignment[1], assignment[2]

        members_before = campaign.distinct_observations
        repo.link(campaign, observation_id=obs.id, similarity=similarity, method=method)
        self._absorb(campaign, obs, indicator_keys, members_before)
        self.refresh(session, campaign)
        if not campaign.officially_corroborated:
            self.link_official_records(session, campaign)
        self.trends.update_campaign(session, campaign)
        logger.info("campaign_assigned campaign_id=%s method=%s observations=%s", campaign.id, method, campaign.distinct_observations)
        return campaign

    def _absorb(self, campaign: ScamCampaign, obs: UserObservation, indicator_keys: set[str], members_before: int) -> None:
        campaign.centroid = update_centroid(campaign.centroid, members_before, obs.embedding)
        if campaign.scam_category in ("unknown", "other") and obs.scam_category not in ("unknown", "other"):
            campaign.scam_category = obs.scam_category
        languages = list(campaign.languages or [])
        if obs.language not in languages:
            languages.append(obs.language)
        campaign.languages = languages
        variations = list(campaign.variations or [])
        sample = obs.redacted_text[:280]
        if sample not in variations and len(variations) < MAX_VARIATIONS:
            variations.append(sample)
        campaign.variations = variations
        merged = list(dict.fromkeys(list(campaign.indicators or []) + sorted(indicator_keys)))
        campaign.indicators = merged[:MAX_INDICATORS]
        seen = as_utc(obs.first_seen)
        if campaign.first_observed is None or seen < as_utc(campaign.first_observed):
            campaign.first_observed = seen
        last = as_utc(obs.last_seen)
        if campaign.last_observed is None or last > as_utc(campaign.last_observed):
            campaign.last_observed = last

    def refresh(self, session: Session, campaign: ScamCampaign) -> None:
        observations, submitters, records = CampaignRepository(session).counts(campaign.id)
        campaign.distinct_observations = observations
        campaign.distinct_submitters = submitters
        campaign.official_record_count = records
        campaign.officially_corroborated = records > 0
        campaign.updated_at = utcnow()

    def link_official_records(self, session: Session, campaign: ScamCampaign) -> int:
        """Link official advisories semantically close to the campaign centroid (and of the same category,
        unless they are near-identical). News and user reports never corroborate a campaign."""
        if not campaign.centroid:
            return 0
        try:
            nearest = self.searcher.nearest_records(session, campaign.centroid, limit=5)
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            logger.warning("campaign_corroboration_failed error=%s", type(exc).__name__)
            return 0
        records = {r.id: r for r in session.query(ScamIntelRecord).filter(ScamIntelRecord.id.in_([i for i, _ in nearest]))}
        linked = 0
        for record_id, sim in nearest:
            record = records.get(record_id)
            if record is None or record.source.verification_status != VerificationStatus.OFFICIAL.value:
                continue
            same_category = record.scam_category == campaign.scam_category and campaign.scam_category not in ("unknown", "other")
            # nearest_records already applied the report floor and stand-out margin.
            if sim >= self.settings.retrieval_record_strong_similarity or same_category:
                if CampaignRepository(session).link(campaign, record_id=record_id, similarity=round(sim, 4), method="official_advisory"):
                    linked += 1
        if linked:
            self.refresh(session, campaign)
        return linked

    def corroborate_record(self, session: Session, record: ScamIntelRecord) -> int:
        """Called when a new official record arrives: link it to matching existing campaigns."""
        if record.source.verification_status != VerificationStatus.OFFICIAL.value or not record.embedding:
            return 0
        # Semantic rules only: URLs/phones inside advisories are mostly official contacts, not scam indicators.
        choice = choose_cluster(
            record.embedding,
            record.scam_category,
            set(),
            self._candidates(session),
            # report -> message-centroid similarity is asymmetric: use the report scale
            join=self.settings.retrieval_record_strong_similarity,
            related=self.settings.retrieval_record_min_similarity,
        )
        if choice is None:
            return 0
        campaign = CampaignRepository(session).get(choice.campaign_id)
        if campaign is None:
            return 0
        if CampaignRepository(session).link(campaign, record_id=record.id, similarity=choice.similarity, method="official_advisory"):
            self.refresh(session, campaign)
            return 1
        return 0

    def merge_similar(self, session: Session) -> int:
        """Merge campaigns whose centroids converged. The larger campaign survives."""
        repo = CampaignRepository(session)
        candidates = self._candidates(session)
        sizes = {c.id: c.size for c in candidates}
        merged = 0
        for group in connected_groups(
            candidates, join=self.settings.campaign_join_similarity, related=self.settings.campaign_related_similarity
        ):
            keep_id = max(group, key=lambda cid: (sizes.get(cid, 0), -cid))
            keep = repo.get(keep_id)
            assert keep is not None
            for cid in group:
                if cid == keep_id:
                    continue
                other = repo.get(cid)
                if other is None:
                    continue
                repo.move_links(other.id, keep.id)
                keep.centroid = update_centroid(keep.centroid, keep.distinct_observations, other.centroid)
                keep.languages = list(dict.fromkeys((keep.languages or []) + (other.languages or [])))
                keep.variations = list(dict.fromkeys((keep.variations or []) + (other.variations or [])))[:MAX_VARIATIONS]
                keep.indicators = list(dict.fromkeys((keep.indicators or []) + (other.indicators or [])))[:MAX_INDICATORS]
                if other.first_observed and (keep.first_observed is None or as_utc(other.first_observed) < as_utc(keep.first_observed)):
                    keep.first_observed = other.first_observed
                if other.last_observed and (keep.last_observed is None or as_utc(other.last_observed) > as_utc(keep.last_observed)):
                    keep.last_observed = other.last_observed
                other.merged_into_id = keep.id
                other.distinct_observations = 0
                merged += 1
            self.refresh(session, keep)
            self.trends.update_campaign(session, keep)
        if merged:
            logger.info("campaigns_merged count=%d", merged)
        return merged
