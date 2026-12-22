"""IN SIMPLE WORDS:
Runs Agent 2 from start to finish with one call: give it the message and Agent 1's result, it runs the
Investigator, then the Risk Analyzer, and returns the final verdict. If something breaks it still
returns a safe result (never 'SAFE' just because something failed).
FLOW: message + Agent 1 result -> Investigator (evidence) -> Risk Analyzer (score) -> InvestigationResult
WHAT'S INSIDE (technical, in easy words):
- class InvestigationService(settings, runtime): glue for Agent 2.
- InvestigationService.investigate(InvestigationInput) -> InvestigationResult
  Calls InvestigatorAgent.investigate (if it crashes, retries with the message only), then
  RiskAnalyzerAgent.assess, then packs everything into the final InvestigationResult JSON
  (verdict, risk_score, evidence, matched_reports, matched_campaigns, sources, explanation, duration_ms).

Agent 2 orchestration: InvestigationInput -> Investigator -> Risk Analyzer -> InvestigationResult.

`InvestigationService.investigate()` is the one reusable entry point. It never raises for expected failures
(Gemini, database, embeddings): the investigation continues with what is available and records limitations.
If the Investigator itself crashes, a rules-only investigation is used instead, and the result is never SAFE
because of the failure.

Future LangGraph node (not wired yet):
    def agent_2_node(state): return {"investigation": service.investigate(InvestigationInput(
        message=state["message"], triage=state["triage"], context=state.get("context", []), request_id=state["request_id"]))}
"""

from __future__ import annotations

import logging
import time

from app.agents.investigator_agent import InvestigatorAgent
from app.agents.risk_analyzer_agent import RiskAnalyzerAgent
from app.config import Settings
from app.intelligence.runtime import IntelligenceRuntime, get_runtime
from app.schemas.intelligence import VerificationStatus
from app.schemas.investigation import (
    InvestigationEvidence,
    InvestigationInput,
    InvestigationResult,
    MatchedReport,
    SourceReference,
    TriageSnapshot,
)

logger = logging.getLogger(__name__)


class InvestigationService:
    def __init__(
        self,
        settings: Settings,
        runtime: IntelligenceRuntime | None = None,
        *,
        investigator: InvestigatorAgent | None = None,
        analyzer: RiskAnalyzerAgent | None = None,
    ) -> None:
        self.settings = settings
        self.runtime = runtime or get_runtime()
        self.investigator = investigator or InvestigatorAgent(settings, self.runtime)
        self.analyzer = analyzer or RiskAnalyzerAgent(settings)

    def investigate(self, inp: InvestigationInput) -> InvestigationResult:
        started = time.monotonic()
        try:
            evidence = self.investigator.investigate(inp)
        except Exception:  # noqa: BLE001
            logger.exception("investigator_failed request_id=%s", inp.request_id)
            evidence = self.investigator.investigate(inp, use_external=False)
            evidence.limitations.append("The investigation failed part-way; only the message's own content was analysed.")

        # The analyzer refuses SAFE when links/numbers/IDs could not be checked against intelligence.
        risk = self.analyzer.assess(inp, evidence)
        result = self._result(inp, evidence, risk, started)
        logger.info(
            "investigation_done request_id=%s verdict=%s risk=%d confidence=%.2f category=%s evidence=%d campaigns=%d "
            "db=%s semantic=%s gemini=%s duration_ms=%d",
            inp.request_id, result.verdict.value, result.risk_score, result.confidence, result.scam_category.value,
            len(result.evidence), len(result.matched_campaigns), evidence.searched_database, evidence.semantic_search_used,
            evidence.used_gemini, result.duration_ms,
        )
        return result

    @staticmethod
    def _result(inp: InvestigationInput, ev: InvestigationEvidence, risk, started: float) -> InvestigationResult:
        reports = [
            MatchedReport(
                record_id=e.record_id,
                title=e.title,
                source_name=e.source_name,
                verification_status=e.verification_status,
                url=e.url,
                published_at=e.published_at,
                similarity=e.similarity,
                match_type=e.match_type,
            )
            for e in ev.evidence
            if e.record_type == "intel_record"
        ]
        sources: dict[str, SourceReference] = {}
        for e in ev.evidence:
            if e.record_type == "intel_record" and e.verification_status != VerificationStatus.USER_REPORTED:
                key = e.url or f"{e.source_name}:{e.record_id}"
                sources.setdefault(
                    key,
                    SourceReference(
                        title=e.title,
                        publisher=e.source_name,
                        url=e.url,
                        published_at=e.published_at,
                        verification_status=e.verification_status,
                    ),
                )
        t = inp.triage
        return InvestigationResult(
            request_id=inp.request_id,
            verdict=risk.verdict,
            scam_category=risk.scam_category,
            risk_score=risk.risk_score,
            risk_level=risk.risk_level,
            confidence=risk.confidence,
            warning_signs=risk.warning_signs,
            evidence=ev.evidence,
            matched_reports=reports,
            matched_campaigns=ev.campaigns,
            sources=list(sources.values()),
            indicators=ev.indicators,
            tactics=ev.tactics,
            explanation=risk.explanation,
            recommended_actions=risk.recommended_actions,
            escalation=risk.escalation,
            limitations=list(dict.fromkeys(ev.limitations)),
            risk_factors=risk.factors,
            confidence_notes=risk.confidence_notes,
            contradictions=risk.contradictions,
            language=inp.effective_language,
            triage=TriageSnapshot(
                intent=t.intent.value,
                urgency=t.urgency.value,
                language=t.language,
                signals=list(inp.effective_signals),
                route=t.route.value,
            ),
            analysis_method="hybrid" if ev.used_gemini else "deterministic_fallback",
            duration_ms=int((time.monotonic() - started) * 1000),
        )
