"""IN SIMPLE WORDS:
Reads one collected report and pulls out structured scam details. It asks Gemini (within a per-cycle
limit), keeps only links/numbers that really appear in the text, and uses simple rules if Gemini is
unavailable.
FLOW: report text -> keyword check -> Gemini (if allowed) -> verify links/numbers -> scam details (or rules)
WHAT'S INSIDE (technical, in easy words):
- class IntelExtractor(settings, gemini): reads one article and pulls out structured scam facts.
  .extract(...) -> ExtractionOutcome: asks Gemini (IntelExtraction schema); if Gemini is off, over budget
    (INTEL_GEMINI_MAX_CALLS_PER_CYCLE) or fails, falls back to .rules().
  .rules(text, lenient) -> ExtractionOutcome: regex-only extraction (tactics, channels, categories, indicators).
  .reset_budget(), .budget_left -> bool: Gemini call counter per cycle.
- ExtractionOutcome: method, is_fraud_related, category, tactics, warning_signs, indicators, modus_operandi,
  impersonated_entities, relevance_reason, rejection_stage, needs_model (wait for Gemini), error.

Structured extraction from collected public reports.

Gemini (via the shared GeminiService) reads relevant reports and returns IntelExtraction. Python then:
- verifies every URL / phone / UPI ID / app the model lists is literally present in the source text
  (anything else is discarded: the model cannot invent evidence),
- drops official contacts (1930, *.gov.in, bank domains) from the indicator list,
- merges rule-detected tactics, and falls back to rules entirely when Gemini is off, failing or out of quota.
Rule-only records are re-extracted later when Gemini is available again.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.config import Settings
from app.intelligence.indicators import ExtractedIndicator, extract_indicators, indicator_in_text
from app.intelligence.taxonomy import (
    TACTIC_LABELS,
    detect_channels,
    detect_tactics,
    infer_categories,
    normalize_category,
    relevance_check,
)
from app.prompts.intel_extraction_prompt import SYSTEM_INSTRUCTION, build_extraction_contents
from app.schemas.intelligence import IndicatorKind, IntelExtraction, ScamCategory
from app.services.gemini_service import (
    GeminiAuthError,
    GeminiError,
    GeminiModelNotFoundError,
    GeminiNotConfiguredError,
    GeminiRateLimitError,
    GeminiService,
)

logger = logging.getLogger(__name__)

_ADVICE_SENTENCE = re.compile(
    r"[^.!?\n।]*\b(do not|don't|never|beware|report|verify|call 1930|cybercrime\.gov\.in|be cautious|avoid|always check)\b[^.!?\n।]*[.!?।]?",
    re.IGNORECASE,
)


@dataclass
class ExtractionOutcome:
    method: str  # "gemini" | "rules"
    is_fraud_related: bool
    scam_category: ScamCategory
    scam_type: str | None = None
    channels: list[str] = field(default_factory=list)
    target_population: list[str] = field(default_factory=list)
    tactics: list[str] = field(default_factory=list)
    warning_signs: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    indicators: list[ExtractedIndicator] = field(default_factory=list)
    summary: str | None = None
    model: str | None = None
    error: str | None = None
    modus_operandi: str | None = None
    impersonated_entities: list[str] = field(default_factory=list)
    # Why the report is (not) relevant: the keyword-stage reason for rules, Gemini's own reason otherwise.
    relevance_reason: str = ""
    rejection_stage: str | None = None  # "keyword" | "model" when is_fraud_related is False
    # Rules only, and relevant only through the lenient cyber-safety terms: Gemini must decide before the
    # record becomes searchable (stored as pending_extraction; backfill asks Gemini later).
    needs_model: bool = False


def _scam_indicators(found: list[ExtractedIndicator]) -> list[ExtractedIndicator]:
    """Indicators worth storing from a public report: never official contacts or e-mail addresses, and
    for links only those with suspicious features (reports also link to news sites and references)."""
    keep = []
    for ind in found:
        if ind.is_official or ind.kind == IndicatorKind.EMAIL or ind.normalized.endswith("1930"):
            continue
        if ind.kind in (IndicatorKind.URL, IndicatorKind.DOMAIN) and not ind.risk_notes:
            continue
        keep.append(ind)
    return keep


class IntelExtractor:
    def __init__(
        self,
        settings: Settings,
        gemini: GeminiService | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.gemini = gemini if gemini is not None else GeminiService(settings)
        self._sleep = sleep
        self._clock = clock
        self._last_call: float | None = None
        self.gemini_disabled_reason: str | None = None
        self.gemini_calls = 0  # this cycle; reset_budget() is called at the start of every cycle

    def reset_budget(self) -> None:
        self.gemini_calls = 0
        self.gemini_disabled_reason = None  # quota/auth problems are re-checked each cycle

    @property
    def budget_left(self) -> bool:
        cap = self.settings.intel_gemini_max_calls_per_cycle
        return cap <= 0 or self.gemini_calls < cap

    def rules(self, text: str, *, require_india: bool = False, lenient: bool = False) -> ExtractionOutcome:
        lower = text.lower()
        decision = relevance_check(lower, require_india=require_india, lenient=lenient)
        relevant = decision.relevant
        needs_model = relevant and lenient and not relevance_check(lower, require_india=require_india).relevant
        hits = detect_tactics(lower)
        tactics = {h.tactic for h in hits}
        indicators = extract_indicators(text)
        categories = infer_categories(lower, tactics)
        category = categories[0] if categories else (ScamCategory.OTHER if relevant else ScamCategory.UNKNOWN)
        advice = []
        for match in _ADVICE_SENTENCE.finditer(text):
            sentence = " ".join(match.group(0).split())
            if 15 <= len(sentence) <= 220 and sentence not in advice:
                advice.append(sentence)
            if len(advice) >= 5:
                break
        return ExtractionOutcome(
            method="rules",
            is_fraud_related=relevant,
            scam_category=category,
            channels=[c.value for c in detect_channels(lower, has_link=any(i.kind == IndicatorKind.URL for i in indicators))],
            tactics=[t.value for t in tactics],
            warning_signs=[TACTIC_LABELS[t] for t in tactics],
            recommendations=advice,
            indicators=_scam_indicators(indicators),
            relevance_reason=decision.reason if not relevant else f"keyword match: {decision.matched}",
            rejection_stage=None if relevant else "keyword",
            needs_model=needs_model,
        )

    def _throttle(self) -> None:
        gap = self.settings.intel_gemini_min_interval_seconds
        if self._last_call is not None and gap > 0:
            wait = gap - (self._clock() - self._last_call)
            if wait > 0:
                self._sleep(wait)
        self._last_call = self._clock()

    def extract(
        self, *, title: str, body: str, source_name: str, published: str, require_india: bool = False, lenient: bool = False
    ) -> ExtractionOutcome:
        text = f"{title}\n{body}"
        fallback = self.rules(text, require_india=require_india, lenient=lenient)
        if not fallback.is_fraud_related:
            return fallback  # do not spend model quota on clearly unrelated releases
        if not self.settings.intel_gemini_extraction:
            fallback.error = "gemini_extraction_disabled"
            return fallback
        if self.gemini_disabled_reason:
            fallback.error = self.gemini_disabled_reason
            return fallback
        if not self.gemini.available:
            fallback.error = "gemini_not_configured"
            return fallback
        if not self.budget_left:
            # Cost control: stored as rules_extracted; `backfill` upgrades it with Gemini in a later cycle.
            fallback.error = "gemini_budget_exhausted"
            return fallback

        self._throttle()
        self.gemini_calls += 1
        try:
            out = self.gemini.generate_structured(
                system_instruction=SYSTEM_INSTRUCTION,
                contents=build_extraction_contents(title=title, source_name=source_name, published=published, body=body[:12000]),
                schema=IntelExtraction,
                request_id="intel-extract",
                max_output_tokens=2048,
            )
        except GeminiError as exc:
            if isinstance(exc, (GeminiAuthError, GeminiModelNotFoundError, GeminiNotConfiguredError)) or (
                isinstance(exc, GeminiRateLimitError) and exc.daily_quota
            ):
                # Will not recover during this run; stop calling and use rules for the rest.
                self.gemini_disabled_reason = exc.kind
            fallback.error = exc.kind
            return fallback
        except Exception:  # noqa: BLE001
            logger.exception("intel_extraction_unexpected_error")
            fallback.error = "gemini_unexpected_error"
            return fallback

        verified: dict[tuple[str, str], ExtractedIndicator] = {}
        dropped = 0
        for candidate in out.mentioned_urls + out.mentioned_phone_numbers + out.other_indicators:
            present = indicator_in_text(candidate, text)
            if not present:
                dropped += 1
            for ind in present:
                if not ind.is_official and ind.kind != IndicatorKind.EMAIL and not ind.normalized.endswith("1930"):
                    verified[(ind.kind.value, ind.normalized)] = ind
        if dropped:
            logger.info("intel_extraction_unverified_indicators_dropped count=%d", dropped)
        for ind in fallback.indicators:  # rule-found phones/UPI/apps/suspicious links are verbatim by construction
            verified.setdefault((ind.kind.value, ind.normalized), ind)

        category = normalize_category(out.scam_category)
        if category in (ScamCategory.UNKNOWN, ScamCategory.OTHER) and fallback.scam_category not in (ScamCategory.UNKNOWN, ScamCategory.OTHER):
            category = fallback.scam_category
        return ExtractionOutcome(
            method="gemini",
            is_fraud_related=out.is_fraud_related,
            scam_category=category,
            scam_type=out.scam_type or None,
            channels=list(dict.fromkeys([c.value for c in out.channels] + fallback.channels)),
            target_population=out.target_population,
            tactics=list(dict.fromkeys([t.value for t in out.tactics] + fallback.tactics)),
            warning_signs=out.warning_signs or fallback.warning_signs,
            recommendations=out.recommendations or fallback.recommendations,
            indicators=list(verified.values()),
            summary=out.summary or None,
            model=self.gemini.model,
            modus_operandi=out.modus_operandi or None,
            impersonated_entities=out.impersonated_entities,
            relevance_reason=out.relevance_reason or ("model: fraud related" if out.is_fraud_related else "model: not fraud related"),
            rejection_stage=None if out.is_fraud_related else "model",
        )
