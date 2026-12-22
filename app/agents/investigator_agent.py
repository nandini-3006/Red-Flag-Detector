"""IN SIMPLE WORDS:
Agent 2, part 1. It gathers evidence about a message: finds links, phone numbers and UPI IDs, spots scam
tricks, asks Gemini what the message is about, then searches the scam database for matching official
advisories, news and user reports, and finds related scam campaigns. It collects facts only; it does
not give the verdict.
FLOW: message -> links/numbers/tricks -> Gemini reading -> database search -> campaigns -> evidence list
WHAT'S INSIDE (technical, in easy words):
- class InvestigatorAgent(settings, runtime): first half of Agent 2. Collects FACTS, does not decide.
- InvestigatorAgent.investigate(InvestigationInput) -> InvestigationEvidence
  1. extract_indicators: URLs, domains, phone numbers, UPI IDs, APK names from the message.
  2. detect_tactics / infer_categories: rule-based tactics (urgency, OTP request, threat ...) and scam type.
  3. Gemini (optional): category, impersonated entity, 'looks legitimate?' summary.
  4. HybridSearcher.search: finds matching official advisories / news / user reports
     (indicator, keyword, semantic, category signals). Each hit becomes an Evidence item with match_reasons.
  5. Matches known scam campaigns by vector similarity.
- Constants: MAX_EVIDENCE, MAX_CAMPAIGNS, MIN_RELEVANCE limit how much evidence is kept.

Agent 2, component 1: Investigator.

Receives the user's message and Agent 1's TriageResult and gathers evidence:
1. Indicators (URLs, domains, phone numbers, UPI IDs, apps) with deterministic domain checks.
2. Tactics and candidate scam categories (rules; Gemini adds context when available).
3. Hybrid retrieval: exact indicator lookup + keyword/full-text + semantic similarity over official
   advisories, reputable news and consented user observations.
4. Related campaigns (via matched observations/advisories, centroid similarity and shared indicators).
5. Source reliability and freshness for every evidence item, and honest limitations.

The Investigator never decides a verdict. Missing matches are recorded as a limitation, never as "safe".
"""

from __future__ import annotations

import logging
from datetime import datetime

from app.config import Settings
from app.db.models import ScamCampaign, ScamIntelRecord, UserObservation, as_utc, utcnow
from app.db.repositories import CampaignRepository, IntelRecordRepository, ObservationRepository
from app.intelligence.clustering import _WEAK_CATEGORIES
from app.intelligence.indicators import extract_indicators, indicator_key
from app.intelligence.runtime import IntelligenceRuntime
from app.intelligence.search import SearchHit
from app.intelligence.similarity import cosine_many, freshness
from app.intelligence.taxonomy import detect_channels, detect_tactics, infer_categories, normalize_category
from app.prompts.investigation_prompt import SYSTEM_INSTRUCTION, build_investigation_contents
from app.schemas.intelligence import IndicatorKind, MessageAnalysis, ScamCategory, SourceType, VerificationStatus
from app.schemas.investigation import (
    DetectedTactic,
    Evidence,
    Indicator,
    InvestigationEvidence,
    InvestigationInput,
    MatchedCampaign,
    MatchType,
)
from app.services.gemini_service import GeminiError
from app.utils.input_normalizer import mask_sensitive, normalize

logger = logging.getLogger(__name__)

MAX_EVIDENCE = 8
MAX_CAMPAIGNS = 3
MIN_RELEVANCE = 0.3
_SHORT_MESSAGE_CHARS = 60


def _age_days(when: datetime | None) -> int | None:
    when = as_utc(when)
    return max(0, (utcnow() - when).days) if when else None


class InvestigatorAgent:
    def __init__(self, settings: Settings, runtime: IntelligenceRuntime) -> None:
        self.settings = settings
        self.runtime = runtime

    # ------------------------------------------------------------------ subject of the investigation
    @staticmethod
    def _subject(inp: InvestigationInput) -> tuple[str, bool]:
        """The text to investigate. A short follow-up ("is this a scam?") refers to the previous user turn."""
        message = inp.message.strip()
        previous_user = [t.text for t in inp.context if t.role == "user"]
        probe = message.lower()
        has_content = bool(extract_indicators(message)) or bool(detect_tactics(probe))
        if previous_user and len(message) < _SHORT_MESSAGE_CHARS and not has_content:
            return f"{previous_user[-1]}\n{message}", True
        return message, False

    # ------------------------------------------------------------------ main entry
    def investigate(self, inp: InvestigationInput, *, use_external: bool = True) -> InvestigationEvidence:
        s = self.settings
        limitations: list[str] = []
        subject, from_context = self._subject(inp)
        norm = normalize(subject, max_llm_chars=s.triage_max_llm_chars, max_detection_chars=s.triage_max_detection_chars)
        if from_context:
            limitations.append("The latest message had no content to check, so the previous message in the conversation was analysed.")
        if norm.truncated:
            limitations.append("The message was very long; only part of it was analysed.")

        indicators = [
            Indicator(kind=i.kind, value=i.value, normalized=i.normalized, risk_notes=i.risk_notes, is_official=i.is_official)
            for i in extract_indicators(norm.clean)
        ]
        rule_hits = detect_tactics(norm.match_text)
        rule_tactics = {h.tactic for h in rule_hits}
        risky_link = any(i.kind == IndicatorKind.URL and i.risk_notes for i in indicators)
        categories = infer_categories(norm.match_text, rule_tactics, has_risky_link=risky_link)
        tactics = [DetectedTactic(tactic=h.tactic, source="rules", evidence=mask_sensitive(h.excerpt)[:200]) for h in rule_hits]
        channels = detect_channels(norm.match_text, has_link=any(i.kind == IndicatorKind.URL for i in indicators))

        evidence = InvestigationEvidence(
            message_excerpt=mask_sensitive(norm.clean[:400]),
            language=inp.effective_language,
            indicators=indicators,
            tactics=tactics,
            candidate_categories=categories,
            channels=channels,
            limitations=limitations,
        )
        if norm.is_empty:
            limitations.append("The message is empty; there is nothing to investigate.")
            return evidence

        if use_external:
            self._model_analysis(inp, norm.llm_text, evidence)
            self._retrieve(norm.clean, evidence)
        return evidence

    # ------------------------------------------------------------------ Gemini (context only)
    def _model_analysis(self, inp: InvestigationInput, llm_text: str, ev: InvestigationEvidence) -> None:
        gemini = self.runtime.gemini
        if not self.settings.investigation_use_gemini:
            ev.limitations.append("Language-model analysis is disabled; rule-based analysis only.")
            return
        if not gemini.available:
            ev.limitations.append("Language model not configured; rule-based analysis only.")
            return
        t = inp.triage
        note = f"intent={t.intent.value}, language={inp.effective_language.value}, signals={[x.value for x in inp.effective_signals]}"
        try:
            analysis = gemini.generate_structured(
                system_instruction=SYSTEM_INSTRUCTION,
                contents=build_investigation_contents(llm_text, inp.context, triage_note=note),
                schema=MessageAnalysis,
                request_id=inp.request_id,
                max_output_tokens=700,
            )
        except GeminiError as exc:
            ev.limitations.append(f"Language model unavailable ({exc.kind}); rule-based analysis only.")
            return
        except Exception:  # noqa: BLE001
            logger.exception("investigator_model_unexpected_error request_id=%s", inp.request_id)
            ev.limitations.append("Language model failed unexpectedly; rule-based analysis only.")
            return

        ev.used_gemini = True
        known = {d.tactic for d in ev.tactics}
        for tactic in analysis.tactics:
            if tactic not in known:
                ev.tactics.append(DetectedTactic(tactic=tactic, source="model", evidence=""))
        category = normalize_category(analysis.scam_category)
        if category not in (ScamCategory.UNKNOWN, ScamCategory.OTHER) and category not in ev.candidate_categories:
            ev.candidate_categories.append(category)
        ev.impersonated_entity = analysis.impersonated_entity or None
        ev.model_says_legitimate = analysis.appears_legitimate
        ev.model_summary = mask_sensitive(analysis.summary)[:300] or None

    # ------------------------------------------------------------------ retrieval
    def _retrieve(self, subject: str, ev: InvestigationEvidence) -> None:
        rt = self.runtime
        if rt.db is None or rt.searcher is None:
            ev.limitations.append(
                "Scam intelligence database is not configured, so the message was not compared with known reports; "
                "the assessment is based on the message content only."
            )
            return
        vector = rt.embedder.embed_one(subject[:2000]) if rt.embedder.available else None
        if vector is None:
            ev.limitations.append("Semantic (meaning-based) search was unavailable; only keyword and exact-indicator matching was used.")
        pairs = [(i.kind.value, i.normalized) for i in ev.indicators if not i.is_official]
        try:
            with rt.db.session() as session:
                ev.intelligence_records_available = IntelRecordRepository(session).count_relevant()
                outcome = rt.searcher.search(
                    session, subject, vector, pairs, limit=MAX_EVIDENCE,
                    categories=[c.value for c in ev.candidate_categories],
                    tactics=list(dict.fromkeys(t.tactic.value for t in ev.tactics)),
                )
                ev.searched_database = True
                ev.semantic_search_used = outcome.semantic_used
                for err in sorted(set(outcome.errors)):
                    ev.limitations.append(f"Part of the intelligence search failed ({err}).")
                self._build_evidence(session, outcome.hits, ev)
                self._match_campaigns(session, vector, ev)
        except Exception as exc:  # noqa: BLE001 - database down etc.
            logger.warning("investigation_retrieval_failed error=%s", type(exc).__name__)
            ev.searched_database = False
            ev.limitations.append("The scam intelligence database could not be reached; the message was not compared with known reports.")
            return
        if ev.intelligence_records_available == 0:
            ev.limitations.append("The intelligence database has no collected reports yet; run the collector to populate it.")
        if not ev.evidence:
            ev.limitations.append("No matching scam reports were found. A missing match does not mean the message is safe.")

    def _build_evidence(self, session, hits: list[SearchHit], ev: InvestigationEvidence) -> None:
        records = IntelRecordRepository(session).get_many(h.id for h in hits if h.kind == "record")
        observations = ObservationRepository(session).get_many(h.id for h in hits if h.kind == "observation")
        half_life = float(self.settings.intel_freshness_days)
        items: list[Evidence] = []
        for h in hits:
            if h.relevance < MIN_RELEVANCE and not h.matched_indicators:
                continue
            match_type = MatchType(h.match_type)
            if h.kind == "record" and h.id in records:
                r: ScamIntelRecord = records[h.id]
                when = r.published_at or r.collected_at
                age = _age_days(when)
                items.append(
                    Evidence(
                        record_type="intel_record",
                        record_id=r.id,
                        title=r.title[:300],
                        snippet=mask_sensitive((r.summary or r.content or "")[:480]),
                        source_name=r.source.name[:120],
                        source_type=SourceType(r.source.source_type),
                        verification_status=VerificationStatus(r.source.verification_status),
                        reliability=r.source.reliability,
                        url=r.url,
                        published_at=as_utc(r.published_at),
                        collected_at=as_utc(r.collected_at),
                        age_days=age,
                        freshness=round(freshness(age, half_life), 3),
                        scam_category=normalize_category(r.scam_category),
                        match_type=match_type,
                        similarity=h.similarity,
                        keyword_score=h.keyword_score,
                        matched_indicators=h.matched_indicators,
                        relevance=h.relevance,
                        match_reasons=h.reasons[:5],
                    )
                )
            elif h.kind == "observation" and h.id in observations:
                o: UserObservation = observations[h.id]
                age = _age_days(o.last_seen)
                reporters = max(1, o.distinct_submitters)
                items.append(
                    Evidence(
                        record_type="user_observation",
                        record_id=o.id,
                        title=f"User-reported message ({reporters} distinct reporter{'s' if reporters != 1 else ''})",
                        snippet=mask_sensitive(o.redacted_text[:480]),
                        source_name="Red Flag Detector user reports",
                        source_type=SourceType.USER_REPORT,
                        verification_status=VerificationStatus.USER_REPORTED,
                        reliability=round(min(0.6, 0.3 + 0.05 * reporters), 2),
                        url=None,
                        published_at=None,
                        collected_at=as_utc(o.first_seen),
                        age_days=age,
                        freshness=round(freshness(age, 90.0), 3),
                        scam_category=normalize_category(o.scam_category),
                        match_type=match_type,
                        similarity=h.similarity,
                        keyword_score=h.keyword_score,
                        matched_indicators=h.matched_indicators,
                        relevance=h.relevance,
                        match_reasons=h.reasons[:5],
                    )
                )
        # De-duplicate the same report reached through several sources (identical titles).
        seen_titles: set[str] = set()
        unique: list[Evidence] = []
        for item in sorted(items, key=lambda e: (e.relevance * (0.5 + 0.5 * e.reliability)), reverse=True):
            key = item.title.lower().strip() if item.record_type == "intel_record" else f"obs:{item.record_id}"
            if key in seen_titles:
                continue
            seen_titles.add(key)
            unique.append(item)
        ev.evidence = unique[:MAX_EVIDENCE]

    def _match_campaigns(self, session, vector: list[float] | None, ev: InvestigationEvidence) -> None:
        repo = CampaignRepository(session)
        reasons: dict[int, tuple[float | None, str]] = {}
        linked = repo.campaigns_for(
            observation_ids=[e.record_id for e in ev.evidence if e.record_type == "user_observation"],
            record_ids=[e.record_id for e in ev.evidence if e.record_type == "intel_record"],
        )
        for cid in linked:
            reasons[cid] = (None, "a matching report belongs to this campaign")
        live = [c for c in repo.live(500)]
        if vector is not None:
            with_centroid = [c for c in live if c.centroid]
            sims = cosine_many(vector, [c.centroid for c in with_centroid])  # type: ignore[misc]
            cats = {c.value for c in ev.candidate_categories}
            for c, sim in zip(with_centroid, sims):
                strong = sim >= self.settings.campaign_join_similarity
                related = sim >= self.settings.campaign_related_similarity and c.scam_category in cats and c.scam_category not in _WEAK_CATEGORIES
                if strong or related:
                    why = reasons[c.id][1] if c.id in reasons else ("very similar wording" if strong else "similar message of the same scam type")
                    reasons[c.id] = (round(sim, 4), why)
        keys = {indicator_key(i.kind, i.normalized) for i in ev.indicators if not i.is_official}
        for c in live:
            if keys & set(c.indicators or []) and c.id not in reasons:
                reasons[c.id] = (None, "shares a link, phone number or UPI ID")
        campaigns: dict[int, ScamCampaign] = repo.get_many(reasons)
        matched: list[MatchedCampaign] = []
        for cid, (sim, why) in reasons.items():
            c = campaigns.get(cid)
            if c is None or c.merged_into_id is not None:
                continue
            matched.append(
                MatchedCampaign(
                    campaign_id=c.id,
                    label=mask_sensitive(c.label)[:200],
                    scam_category=normalize_category(c.scam_category),
                    status=c.status if c.status in ("emerging", "active", "declining", "unverified") else "unverified",  # type: ignore[arg-type]
                    officially_corroborated=c.officially_corroborated,
                    first_observed=as_utc(c.first_observed),
                    last_observed=as_utc(c.last_observed),
                    distinct_observations=c.distinct_observations,
                    distinct_submitters=c.distinct_submitters,
                    languages=list(c.languages or []),
                    similarity=sim,
                    match_reason=why,
                )
            )
        matched.sort(key=lambda m: (m.officially_corroborated, m.similarity or 0, m.distinct_observations), reverse=True)
        ev.campaigns = matched[:MAX_CAMPAIGNS]
