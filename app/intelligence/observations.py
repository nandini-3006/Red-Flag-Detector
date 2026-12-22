"""IN SIMPLE WORDS:
Saves a scam message that a user explicitly agreed to share. It hides personal details first, detects
forwarded copies so they are not counted twice, stores who reported it only as a secret code, and adds
it to a scam campaign.
FLOW: message + consent -> redact -> duplicate? -> save -> count reporter (hashed) -> assign campaign
WHAT'S INSIDE (technical, in easy words):
- class ObservationService(db, settings, embedder, tracker)
  .submit(message, consent, consent_version, submitter_id, channel, industry?)
    -> ObservationReceipt
  Stores a user-reported scam message: requires consent (else ConsentRequiredError), checks length
  (MIN_CHARS..MAX_CHARS), redacts personal data, detects duplicates / near-duplicates, extracts indicators,
  embeds, assigns a campaign. Submitter IDs are stored only as salted hashes.
  Milestone 2: also validates consent_version (ACCEPTED_CONSENT_VERSIONS) and channel (CHANNELS), stores the
  industry (industry_classifier), and the
  impersonated organisations. The receipt says verification_status="user_reported": a single report is
  never treated as confirmed (risk_analyzer caps observation evidence; only official/news sources confirm).
  Called by: routes/investigation.py POST /api/v1/observations.

User-submitted suspicious messages (opt-in only).

Rules enforced here:
- Nothing is stored without explicit consent (`consent=True` plus the consent text version shown to the user).
  Investigations (Agent 2) never call this service: WhatsApp conversations are not stored automatically.
- Personal data is redacted before storage (OTP/PIN codes, card/account/Aadhaar/PAN numbers, e-mails,
  salutation names). Only the redacted text is kept.
- Observations are `user_reported` and are kept apart from official intelligence.
- Exact forwards (same normalized text) and near-identical forwards update the existing observation instead of
  creating a new one; the same submitter forwarding again does not raise the distinct-submitter count.
- Submitter ids are stored only as HMAC-SHA256 with OBSERVATION_HASH_SALT; without a salt submitters are not counted.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re

from app.config import Settings
from app.db.models import UserObservation
from app.db.repositories import CampaignRepository, IndicatorRepository, ObservationRepository
from app.db.session import Database
from app.intelligence.campaign_tracker import CampaignTracker
from app.intelligence.embeddings import EmbeddingService
from app.intelligence.indicators import extract_indicators, indicator_key
from app.intelligence.normalization import build_search_text, fingerprint, language_of, redact_personal, template_hash
from app.intelligence.similarity import near_duplicate
from app.intelligence.taxonomy import detect_tactics, infer_categories
from app.schemas.intelligence import IndicatorKind, ObservationReceipt, ScamCategory
from app.schemas.support import Industry
from app.services.industry_classifier import classify_industry, detect_impersonated_entities

logger = logging.getLogger(__name__)

CONSENT_VERSION = "obs-consent-v1"
ACCEPTED_CONSENT_VERSIONS = frozenset({CONSENT_VERSION})
CHANNELS = frozenset({"whatsapp", "sms", "call", "email", "telegram", "instagram", "facebook", "web", "app", "other"})
MIN_CHARS = 15
MAX_CHARS = 5000
NEAR_DUPLICATE_JACCARD = 0.7  # word-3-shingle overlap; a light edit of a short message still scores ~0.7


class ConsentRequiredError(ValueError):
    pass


class ObservationService:
    def __init__(self, db: Database, settings: Settings, embedder: EmbeddingService, tracker: CampaignTracker) -> None:
        self.db = db
        self.settings = settings
        self.embedder = embedder
        self.tracker = tracker

    @staticmethod
    def _industry(supplied: str | None, category: str, text: str) -> str:
        if supplied and supplied in Industry._value2member_map_:
            return supplied
        return classify_industry(category, text).value

    def _submitter_hash(self, submitter_id: str | None) -> str | None:
        salt = self.settings.observation_hash_salt.get_secret_value() if self.settings.observation_hash_salt else ""
        if not submitter_id or not salt:
            return None
        normalized = re.sub(r"[^0-9a-z]", "", submitter_id.lower())[-15:]
        return hmac.new(salt.encode(), normalized.encode(), hashlib.sha256).hexdigest()

    def submit(
        self,
        *,
        message: str,
        consent: bool,
        consent_version: str,
        submitter_id: str | None = None,
        channel: str = "whatsapp",
        industry: str | None = None,
    ) -> ObservationReceipt:
        if not consent:
            raise ConsentRequiredError("explicit consent is required before a message is stored")
        if consent_version not in ACCEPTED_CONSENT_VERSIONS:
            raise ConsentRequiredError("unknown consent version: the user must accept the current consent text")
        channel = (channel or "other").strip().lower()
        if channel not in CHANNELS:
            channel = "other"
        redacted = redact_personal(message)[:MAX_CHARS]
        if len(redacted) < MIN_CHARS:
            return ObservationReceipt(stored=False, message="Message too short to be a useful observation.")
        submitter = self._submitter_hash(submitter_id)
        fp = fingerprint(redacted)
        tmpl = template_hash(redacted)

        vector = self.embedder.embed_one(redacted)
        indicators = [i for i in extract_indicators(redacted) if i.kind != IndicatorKind.EMAIL and not i.is_official]

        with self.db.session() as s:
            repo = ObservationRepository(s)
            duplicate = repo.by_fingerprint(fp)
            if duplicate is None:
                # Near-identical forwards (an added word, different punctuation or numbers): same template, or
                # semantically closest observations, confirmed by word-shingle overlap.
                candidates = repo.by_template(tmpl)
                try:
                    close = (
                        self.tracker.searcher.nearest_observations(s, vector, limit=5)
                        if vector is not None
                        else self.tracker.searcher.keyword_observations(s, redacted, limit=5)
                    )
                    candidates += list(repo.get_many(i for i, _ in close).values())
                except Exception as exc:  # noqa: BLE001 - dedupe degrades to exact matching
                    s.rollback()
                    logger.warning("observation_near_duplicate_search_failed error=%s", type(exc).__name__)
                new_keys = {indicator_key(i.kind, i.normalized) for i in indicators}
                ind_repo = IndicatorRepository(s)
                for candidate in candidates:
                    if not near_duplicate(redacted, candidate.redacted_text, NEAR_DUPLICATE_JACCARD):
                        continue
                    known = {indicator_key(i.kind, i.normalized_value) for i in ind_repo.for_observation(candidate.id)}
                    if new_keys <= known:  # a variant with a new number / link / UPI ID is new intelligence
                        duplicate = candidate
                        break
            if duplicate is not None:
                repo.register_submitter(duplicate, submitter)
                if duplicate.industry is None:  # rows stored before Milestone 2
                    duplicate.industry = self._industry(industry, duplicate.scam_category, duplicate.redacted_text)
                    duplicate.impersonated_entities = detect_impersonated_entities(duplicate.redacted_text)
                campaign_id = CampaignRepository(s).campaign_for_observation(duplicate.id)
                if campaign_id is not None:
                    campaign = CampaignRepository(s).get(campaign_id)
                    self.tracker.refresh(s, campaign)  # type: ignore[arg-type]
                    self.tracker.trends.update_campaign(s, campaign)  # type: ignore[arg-type]
                logger.info("observation_duplicate observation_id=%s", duplicate.id)
                return ObservationReceipt(
                    stored=False,
                    duplicate=True,
                    observation_id=duplicate.id,
                    campaign_id=campaign_id,
                    scam_category=ScamCategory(duplicate.scam_category) if duplicate.scam_category in ScamCategory._value2member_map_ else ScamCategory.OTHER,
                    industry=duplicate.industry,
                    impersonated_entities=list(duplicate.impersonated_entities or []),
                    message="Already reported; counted without creating a duplicate.",
                )

            lower = redacted.lower()
            tactics = {h.tactic for h in detect_tactics(lower)}
            risky_link = any(i.kind == IndicatorKind.URL and i.risk_notes for i in indicators)
            categories = infer_categories(lower, tactics, has_risky_link=risky_link)
            category = categories[0] if categories else ScamCategory.UNKNOWN
            obs_industry = self._industry(industry, category.value, redacted)
            entities = detect_impersonated_entities(redacted)

            obs = repo.add(
                UserObservation(
                    fingerprint=fp,
                    template_hash=tmpl,
                    redacted_text=redacted,
                    language=language_of(redacted).value,
                    channel=channel[:32],
                    scam_category=category.value,
                    tactics=[t.value for t in tactics],
                    consent_version=consent_version[:32],
                    submission_count=0,
                    distinct_submitters=0,
                    search_text=build_search_text(redacted),
                    embedding=vector,
                    embedding_model=self.embedder.model_name if vector else None,
                    industry=obs_industry,
                    impersonated_entities=entities,
                )
            )
            repo.register_submitter(obs, submitter)
            ind_repo = IndicatorRepository(s)
            for ind in indicators:
                ind_repo.add(kind=ind.kind.value, value=ind.value, normalized=ind.normalized, origin="user_report", observation_id=obs.id)
            campaign = self.tracker.assign_observation(s, obs, {indicator_key(i.kind, i.normalized) for i in indicators})
            logger.info("observation_stored observation_id=%s campaign_id=%s category=%s", obs.id, campaign.id, category.value)
            return ObservationReceipt(
                stored=True,
                observation_id=obs.id,
                campaign_id=campaign.id,
                scam_category=category,
                industry=obs_industry,
                impersonated_entities=entities,
                indicators_count=len(indicators),
                message="Stored as an unverified user report. Thank you.",
            )
