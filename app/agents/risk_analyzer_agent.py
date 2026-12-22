"""IN SIMPLE WORDS:
Agent 2, part 2. It turns the evidence into a risk score (0-100) using fixed, explainable points (for
example 'asks for OTP' = 35 points), a separate confidence, a verdict (SAFE / SUSPICIOUS / KNOWN_SCAM),
warning signs, advice and whether the user should act urgently.
FLOW: evidence -> add points per warning sign and matched report -> score, confidence -> verdict + advice
WHAT'S INSIDE (technical, in easy words):
- class RiskAnalyzerAgent(settings): second half of Agent 2. Turns evidence into a decision. No Gemini.
- RiskAnalyzerAgent.assess(InvestigationInput, InvestigationEvidence) -> RiskAssessment
  Adds points for each factor (TACTIC_POINTS for tactics, risky links, indicator matches, official advisories,
  category-only matches get few points), caps each group (CAPS), then sets:
  SCAM_PATTERNS: a whole known scheme (e.g. digital arrest = legal threat + secrecy or payment demand) adds up
  to 20 points; found entirely by the rules it also sets a minimum score of PATTERN_FLOOR (60).
  verdict SAFE / SUSPICIOUS / KNOWN_SCAM, risk_score 0-100, risk_level low/medium/high/critical, confidence,
  warning signs, recommended actions and escalation (none / advise_caution / recommend_reporting / urgent_assistance).
- HARD_TACTICS / REQUEST_TACTICS: tactics that count as strong scam proof.
- _level(score) -> RiskLevel, _severity(points) -> 'low'/'medium'/'high'.

Agent 2, component 2: Risk Analyzer.

Deterministic, explainable scoring of the Investigator's evidence. Every point of the risk score comes from a
named RiskFactor. Gemini's contribution is limited to model-assessed tactics (half weight, capped) and a
"looks routine" opinion that can only lower risk when no rule-based red flag exists. Gemini never certifies
a scam: KNOWN_SCAM requires corroboration from stored intelligence (official/news reports, indicator matches
or an officially corroborated campaign) on top of the message's own warning signs.

Risk score (0-100): how dangerous the message looks.       Confidence (0-1): how sure we are.
These are computed separately: strong warning signs with no supporting intelligence = high risk, moderate confidence.

SAFE is never produced because a database, model or embedding service failed: SAFE requires no warning signs,
no unverifiable suspicious indicators, and a completed intelligence search when the message contains links,
numbers or IDs.
"""

from __future__ import annotations

from app.config import Settings
from app.intelligence.taxonomy import CONTEXT_ONLY_TACTICS, TACTIC_LABELS, protective_advice_present
from app.schemas.intelligence import IndicatorKind, ScamCategory, Tactic, VerificationStatus
from app.schemas.investigation import (
    EscalationLevel,
    EscalationRecommendation,
    Evidence,
    InvestigationEvidence,
    InvestigationInput,
    MatchType,
    RiskAssessment,
    RiskFactor,
    RiskLevel,
    Verdict,
    WarningSign,
)
from app.schemas.triage import CRITICAL_SIGNALS, HIGH_SIGNALS, Signal

TACTIC_POINTS: dict[Tactic, int] = {
    Tactic.CREDENTIAL_REQUEST: 35,
    Tactic.COLLECT_REQUEST_PIN: 35,
    Tactic.REMOTE_ACCESS_APP: 35,
    Tactic.MALICIOUS_APP_DOWNLOAD: 25,
    Tactic.QR_CODE_PAYMENT: 20,
    Tactic.THREAT_LEGAL: 20,
    Tactic.UNREALISTIC_RETURNS: 20,
    Tactic.THREAT_DISCONNECTION: 15,
    Tactic.ACCOUNT_SUSPENSION: 15,
    Tactic.PERSONAL_INFO_REQUEST: 15,
    Tactic.PAYMENT_REQUEST: 15,
    Tactic.REFUND_MANIPULATION: 15,
    Tactic.SECRECY_ISOLATION: 15,
    Tactic.PRIZE_REWARD: 15,
    Tactic.FAKE_CUSTOMER_CARE: 15,
    Tactic.JOB_OFFER: 12,
    Tactic.URGENCY: 10,
    Tactic.SUSPICIOUS_LINK: 8,
    Tactic.IMPERSONATION_BANK: 5,
    Tactic.IMPERSONATION_GOVERNMENT: 5,
    Tactic.IMPERSONATION_COMPANY: 5,
}
HARD_TACTICS = frozenset(
    {Tactic.CREDENTIAL_REQUEST, Tactic.COLLECT_REQUEST_PIN, Tactic.REMOTE_ACCESS_APP, Tactic.MALICIOUS_APP_DOWNLOAD, Tactic.QR_CODE_PAYMENT}
)
REQUEST_TACTICS = HARD_TACTICS | {Tactic.PAYMENT_REQUEST, Tactic.PERSONAL_INFO_REQUEST, Tactic.SUSPICIOUS_LINK, Tactic.REFUND_MANIPULATION}
_LINK_NOTE_POINTS = (
    ("mentions '", 25, True),
    ("punycode", 20, True),
    ("raw IP", 15, True),
    ("shortener", 10, True),
    ("domain ending", 10, False),
    ("bait words", 8, False),
    ("unusually long", 5, False),
    ("HTTPS", 5, False),
)
CAPS = {"content": 70, "indicator": 35, "intelligence": 40, "campaign": 15, "model": 15, "pattern": 20}

# Well-known scam schemes = a combination of tactics. When the message shows the whole combination, the danger is
# much higher than the single signs suggest (e.g. a legal threat alone vs. legal threat + "tell no one" + "transfer
# to an RBI account" = digital arrest). (code, label, all required, at least one of)
SCAM_PATTERNS: list[tuple[str, str, frozenset[Tactic], frozenset[Tactic]]] = [
    ("digital_arrest", "Matches the 'digital arrest' scam: a legal threat plus secrecy or a payment demand",
     frozenset({Tactic.THREAT_LEGAL}), frozenset({Tactic.SECRECY_ISOLATION, Tactic.PAYMENT_REQUEST})),
    ("account_block", "Matches the account-block / KYC scam: a block threat plus a link or a request for details",
     frozenset({Tactic.ACCOUNT_SUSPENSION}),
     frozenset({Tactic.SUSPICIOUS_LINK, Tactic.CREDENTIAL_REQUEST, Tactic.PERSONAL_INFO_REQUEST, Tactic.MALICIOUS_APP_DOWNLOAD})),
    ("utility_disconnection", "Matches the bill / disconnection scam: a cut-off threat plus a number, link, app or payment",
     frozenset({Tactic.THREAT_DISCONNECTION}),
     frozenset({Tactic.FAKE_CUSTOMER_CARE, Tactic.PAYMENT_REQUEST, Tactic.SUSPICIOUS_LINK, Tactic.REMOTE_ACCESS_APP, Tactic.MALICIOUS_APP_DOWNLOAD})),
    ("task_job", "Matches the task / part-time job scam: an easy job offer plus a payment demand",
     frozenset({Tactic.JOB_OFFER}), frozenset({Tactic.PAYMENT_REQUEST})),
    ("prize_fee", "Matches the prize / lottery scam: a prize plus a fee or a request for details",
     frozenset({Tactic.PRIZE_REWARD}), frozenset({Tactic.PAYMENT_REQUEST, Tactic.PERSONAL_INFO_REQUEST, Tactic.CREDENTIAL_REQUEST})),
    ("investment", "Matches the investment scam: guaranteed returns plus a payment or a link",
     frozenset({Tactic.UNREALISTIC_RETURNS}), frozenset({Tactic.PAYMENT_REQUEST, Tactic.SUSPICIOUS_LINK})),
    ("refund_trick", "Matches the refund trick: a refund story plus a PIN, QR code, remote-access app or OTP",
     frozenset({Tactic.REFUND_MANIPULATION}),
     frozenset({Tactic.COLLECT_REQUEST_PIN, Tactic.QR_CODE_PAYMENT, Tactic.REMOTE_ACCESS_APP, Tactic.CREDENTIAL_REQUEST})),
]
PATTERN_FLOOR = 60  # a complete, rule-detected scheme is high risk on its own


def _level(score: int) -> RiskLevel:
    if score >= 75:
        return RiskLevel.CRITICAL
    if score >= 50:
        return RiskLevel.HIGH
    if score >= 25:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def _severity(points: int) -> str:
    return "critical" if points >= 30 else "high" if points >= 15 else "medium" if points >= 8 else "low"


class RiskAnalyzerAgent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def assess(self, inp: InvestigationInput, ev: InvestigationEvidence) -> RiskAssessment:
        factors: list[RiskFactor] = []
        signs: list[WarningSign] = []
        contradictions: list[str] = []
        conf_notes: list[str] = []

        def add(group: str, code: str, label: str, points: int, *, sign: bool = True) -> None:
            factors.append(RiskFactor(code=code, label=label[:200], points=points, group=group))  # type: ignore[arg-type]
            if sign and points > 0:
                signs.append(WarningSign(code=code, label=label[:200], severity=_severity(points)))  # type: ignore[arg-type]

        # ---------------- content (message's own warning signs)
        rule_tactics = {t.tactic for t in ev.tactics if t.source == "rules"}
        model_tactics = {t.tactic for t in ev.tactics if t.source == "model"} - rule_tactics
        content_points = 0
        for tactic in sorted(rule_tactics, key=lambda t: -TACTIC_POINTS.get(t, 0)):
            pts = TACTIC_POINTS.get(tactic, 5)
            pts = min(pts, CAPS["content"] - content_points)
            if pts <= 0:
                break
            content_points += pts
            add("content", f"tactic:{tactic.value}", TACTIC_LABELS[tactic], pts, sign=tactic not in CONTEXT_ONLY_TACTICS)
        if rule_tactics & CONTEXT_ONLY_TACTICS and rule_tactics & REQUEST_TACTICS:
            bonus = min(10, CAPS["content"] - content_points)
            if bonus > 0:
                content_points += bonus
                add("content", "impersonation_with_request", "Claims to be an organisation and asks you to act", bonus)
        model_points = 0
        for tactic in model_tactics:
            pts = min(TACTIC_POINTS.get(tactic, 5) // 2, CAPS["model"] - model_points)
            if pts <= 0:
                break
            model_points += pts
            add("content", f"model_tactic:{tactic.value}", f"{TACTIC_LABELS[tactic]} (model-assessed)", pts)

        # ---------------- known scam scheme (combination of tactics)
        pattern_points = 0
        pattern_floor = False
        # Links and numbers found by the indicator extractor also complete a scheme: a non-official link counts as a
        # suspicious link, a phone number to call counts as the "call this number" step.
        seen = set(rule_tactics)
        if any(i.kind == IndicatorKind.URL and not i.is_official for i in ev.indicators):
            seen.add(Tactic.SUSPICIOUS_LINK)
        if any(i.kind == IndicatorKind.PHONE for i in ev.indicators):
            seen.add(Tactic.FAKE_CUSTOMER_CARE)
        all_tactics = seen | model_tactics
        for code, label, required, any_of in SCAM_PATTERNS:
            hit = all_tactics & any_of
            if not (required <= all_tactics and hit):
                continue
            by_rules = required <= seen and bool(seen & any_of)
            pts = min(20 if by_rules else 10, CAPS["pattern"] - pattern_points)
            if pts <= 0:
                break
            pattern_points += pts
            pattern_floor = pattern_floor or by_rules
            add("pattern", f"pattern:{code}", label + ("" if by_rules else " (partly model-assessed)"), pts)

        # ---------------- indicators
        indicator_points = 0
        risky_links = 0
        hard_link = False
        for ind in ev.indicators:
            if ind.kind != IndicatorKind.URL or ind.is_official or not ind.risk_notes:
                continue
            link_pts = 0
            for needle, pts, hard in _LINK_NOTE_POINTS:
                if any(needle in note for note in ind.risk_notes):
                    link_pts += pts
                    hard_link = hard_link or hard
            link_pts = min(30, link_pts, CAPS["indicator"] - indicator_points)
            if link_pts > 0:
                risky_links += 1
                indicator_points += link_pts
                add("indicator", "risky_link", f"Suspicious link {ind.normalized[:80]}: {'; '.join(ind.risk_notes[:2])}", link_pts)
        for ind in ev.indicators:
            if ind.kind == IndicatorKind.PHONE and "international number" in ind.risk_notes and indicator_points < CAPS["indicator"]:
                indicator_points += 5
                add("indicator", "international_number", f"Uses an international phone number ({ind.value[:20]})", 5)
                break

        # ---------------- intelligence
        intel_points = 0
        corroborated_official = False
        corroborated_any = False
        counted_observation = False
        counted_category = False
        for e in ev.evidence[:5]:
            if e.record_type == "user_observation":
                # User reports are summarised once; their breadth is scored by the campaign factor.
                if counted_observation:
                    continue
                counted_observation = True
            if e.match_type == MatchType.CATEGORY:
                if counted_category:
                    continue  # one "this type of scam is documented" factor is enough
                counted_category = True
            pts, label = self._evidence_points(e, self._strong(e))
            pts = min(pts, CAPS["intelligence"] - intel_points)
            if pts <= 0:
                continue
            intel_points += pts
            add("intelligence", f"evidence:{e.record_type}:{e.record_id}", label, pts)
            if e.match_type == MatchType.CATEGORY:
                continue  # describes the scam type, does not corroborate this specific message
            corroborated_any = True
            if e.verification_status == VerificationStatus.OFFICIAL and (e.matched_indicators or self._strong(e) or e.relevance >= 0.7):
                corroborated_official = True

        # ---------------- campaigns
        campaign_points = 0
        for c in ev.campaigns:
            if c.officially_corroborated:
                pts, label = 15, f"Part of a scam campaign confirmed by an official advisory ({c.status})"
                corroborated_official = True
            elif c.status in ("active", "emerging") and c.distinct_submitters >= 3:
                pts, label = 10, f"Matches an {c.status} campaign reported by {c.distinct_submitters} people (unverified)"
            else:
                pts, label = 3, "Resembles a message other users reported (unverified)"
            pts = min(pts, CAPS["campaign"] - campaign_points)
            if pts > 0:
                campaign_points += pts
                corroborated_any = True
                add("campaign", f"campaign:{c.campaign_id}", label, pts)

        # ---------------- user situation (Agent 1)
        signals = set(inp.effective_signals)
        harmed = bool(signals & CRITICAL_SIGNALS)
        exposed = bool(signals & HIGH_SIGNALS)
        situation_points = 10 if harmed else 5 if exposed else 0
        if situation_points:
            add(
                "user_situation",
                "user_reports_harm" if harmed else "user_reports_exposure",
                "You may already have lost money or shared sensitive details" if harmed else "You may have shared details or clicked a link",
                situation_points,
            )

        # ---------------- mitigating evidence
        hard_flags = bool(rule_tactics & HARD_TACTICS) or hard_link
        red_flag_tactics = rule_tactics - CONTEXT_ONLY_TACTICS
        message_text = ev.message_excerpt.lower()
        mitigation = 0
        if ev.model_says_legitimate and not red_flag_tactics and not risky_links:
            mitigation -= 15
            add("mitigating", "model_routine_message", "Reads like a routine informational message (model assessment)", -15, sign=False)
        if protective_advice_present(message_text) and not (rule_tactics & REQUEST_TACTICS):
            mitigation -= 15
            add("mitigating", "protective_advice", "Contains standard safety advice (\"do not share your OTP\")", -15, sign=False)
        links = [i for i in ev.indicators if i.kind == IndicatorKind.URL]
        if links and all(i.is_official for i in links) and not hard_flags:
            mitigation -= 10
            add("mitigating", "official_links_only", "All links point to official domains", -10, sign=False)

        # ---------------- contradictions
        if links and all(i.is_official for i in links) and rule_tactics & {Tactic.CREDENTIAL_REQUEST, Tactic.COLLECT_REQUEST_PIN}:
            contradictions.append("The link looks official, but genuine organisations never ask for OTPs or PINs.")
        if ev.model_says_legitimate and hard_flags:
            contradictions.append("The language model considered the message routine, but rule-based checks found serious red flags.")
        if corroborated_any and content_points == 0 and indicator_points == 0:
            contradictions.append("The message resembles known scam reports but shows no warning signs of its own; similarity alone is not proof.")

        score = (content_points + model_points + pattern_points + indicator_points + intel_points + campaign_points
                 + situation_points + mitigation)
        if hard_flags:
            score = max(score, 50)  # an OTP/PIN request, remote-access app, APK or deceptive link is dangerous on its own
        if pattern_floor:
            score = max(score, PATTERN_FLOOR)  # the whole scheme of a well-known scam, found by the rules

        score = max(0, min(100, score))

        # ---------------- verdict
        indicators_present = any(not i.is_official and i.kind != IndicatorKind.EMAIL for i in ev.indicators)
        unverifiable = indicators_present and not ev.searched_database
        substantial = len(ev.message_excerpt.split()) >= 4
        official_indicator_match = any(
            e.matched_indicators and e.verification_status == VerificationStatus.OFFICIAL for e in ev.evidence
        )
        if (official_indicator_match and score >= 50) or (
            (corroborated_official or self._news_corroboration(ev)) and (content_points + indicator_points) >= 20 and score >= 60
        ):
            verdict = Verdict.KNOWN_SCAM
        elif (
            score < 15
            and not hard_flags
            and not red_flag_tactics
            and not risky_links
            and not unverifiable
            and substantial
            and not (signals & (CRITICAL_SIGNALS | HIGH_SIGNALS))
        ):
            verdict = Verdict.SAFE
        else:
            verdict = Verdict.SUSPICIOUS

        # ---------------- confidence (separate from risk)
        confidence = self._confidence(
            verdict=verdict,
            ev=ev,
            hard_flags=hard_flags,
            red_flags=len(red_flag_tactics),
            corroborated_official=corroborated_official,
            corroborated_any=corroborated_any,
            contradictions=contradictions,
            substantial=substantial,
            notes=conf_notes,
        )
        if verdict == Verdict.KNOWN_SCAM and confidence < 0.6:
            verdict = Verdict.SUSPICIOUS
            conf_notes.append("Downgraded from KNOWN_SCAM: confidence below 0.6.")

        category = self._category(ev, verdict)
        actions = self._actions(verdict, category, rule_tactics | model_tactics, harmed or exposed)
        escalation = self._escalation(inp, verdict, score, harmed, exposed)
        explanation = self._explain(verdict, score, confidence, factors, ev, contradictions)
        return RiskAssessment(
            verdict=verdict,
            scam_category=category,
            risk_score=score,
            risk_level=_level(score),
            confidence=round(confidence, 2),
            factors=factors,
            confidence_notes=conf_notes,
            contradictions=contradictions,
            warning_signs=sorted(signs, key=lambda w: ["critical", "high", "medium", "low"].index(w.severity)),
            explanation=explanation,
            recommended_actions=actions,
            escalation=escalation,
        )

    # ------------------------------------------------------------------ helpers
    def _strong(self, e: Evidence) -> bool:
        """Strong semantic match on the scale of the evidence type (reports are compared asymmetrically)."""
        s = self.settings
        threshold = s.retrieval_record_strong_similarity if e.record_type == "intel_record" else s.retrieval_strong_similarity
        return (e.similarity or 0.0) >= threshold

    @staticmethod
    def _evidence_points(e: Evidence, strong_match: bool) -> tuple[int, str]:
        official = e.verification_status == VerificationStatus.OFFICIAL
        news = e.verification_status == VerificationStatus.REPUTABLE_NEWS
        weight = max(0.5, e.freshness)  # old advisories still count, at least half
        if e.matched_indicators:
            # user reports: reliability >= 0.45 means 3+ distinct reporters
            base = 35 if official else 20 if news else 15 if e.reliability >= 0.45 else 10
            where = f"an official {e.source_name} report" if official else e.source_name
            return base, f"A link/number/ID in this message appears in {where}"
        if e.match_type == MatchType.CATEGORY:
            # Only the TYPE of scam matches (category + shared tactics): context, not corroboration.
            if e.relevance < 0.3:
                return 0, ""
            base = 5 if official else 3 if news else 0
            return int(round(base * weight)), f"{'An official advisory' if official else 'A news report'} describes this type of scam: {e.title[:100]}"
        strong = strong_match or e.relevance >= 0.7
        if strong:
            base = 20 if official else 12 if news else 8
        elif e.relevance >= 0.4:
            base = 12 if official else 6 if news else 3
        else:
            return 0, ""
        what = "Closely matches" if strong else "Is similar to"
        return int(round(base * weight)), f"{what} {'an official advisory' if official else 'a news report' if news else 'messages reported by users'}: {e.title[:100]}"

    def _news_corroboration(self, ev: InvestigationEvidence) -> bool:
        return any(
            e.verification_status == VerificationStatus.REPUTABLE_NEWS and (e.matched_indicators or self._strong(e)) for e in ev.evidence
        )

    @staticmethod
    def _confidence(
        *,
        verdict: Verdict,
        ev: InvestigationEvidence,
        hard_flags: bool,
        red_flags: int,
        corroborated_official: bool,
        corroborated_any: bool,
        contradictions: list[str],
        substantial: bool,
        notes: list[str],
    ) -> float:
        if verdict == Verdict.SAFE:
            c = 0.45
            notes.append("Base 0.45 for a SAFE verdict (absence of warning signs is weaker evidence than their presence).")
            if ev.searched_database and ev.intelligence_records_available > 0:
                c += 0.15
                notes.append("+0.15 intelligence search completed without matches.")
            if ev.model_says_legitimate:
                c += 0.1
                notes.append("+0.10 language model also reads it as routine.")
            return max(0.05, min(0.8, c))
        c = 0.4
        notes.append("Base 0.40.")
        if hard_flags:
            c += 0.2
            notes.append("+0.20 unambiguous red flag (OTP/PIN request, remote access, APK or deceptive link).")
        if red_flags >= 2:
            c += 0.1
            notes.append("+0.10 several independent warning signs.")
        if corroborated_official:
            c += 0.2
            notes.append("+0.20 corroborated by official intelligence.")
        elif corroborated_any:
            c += 0.1
            notes.append("+0.10 similar to news reports or user reports.")
        if ev.used_gemini and ev.model_says_legitimate is False and red_flags:
            c += 0.05
            notes.append("+0.05 language model independently reads the message as non-routine.")
        if not ev.searched_database:
            c -= 0.1
            notes.append("-0.10 intelligence database not searched.")
        elif ev.intelligence_records_available == 0:
            c -= 0.1
            notes.append("-0.10 intelligence database is empty.")
        if ev.searched_database and not ev.semantic_search_used:
            c -= 0.05
            notes.append("-0.05 semantic search unavailable.")
        if not ev.used_gemini:
            c -= 0.05
            notes.append("-0.05 no language-model context.")
        if contradictions:
            penalty = min(0.2, 0.1 * len(contradictions))
            c -= penalty
            notes.append(f"-{penalty:.2f} contradictory evidence.")
        if not substantial:
            c -= 0.15
            notes.append("-0.15 very little message content.")
        return max(0.05, min(0.95, c))

    @staticmethod
    def _category(ev: InvestigationEvidence, verdict: Verdict) -> ScamCategory:
        if verdict == Verdict.SAFE:
            return ScamCategory.UNKNOWN  # no scam category is asserted for a message judged safe
        candidates = ev.candidate_categories
        corroborating = [e.scam_category for e in ev.evidence if e.scam_category not in (ScamCategory.UNKNOWN, ScamCategory.OTHER)]
        for cat in corroborating:
            if cat in candidates:
                return cat
        if candidates:
            return candidates[0]
        if corroborating:
            return corroborating[0]
        return ScamCategory.UNKNOWN

    @staticmethod
    def _actions(verdict: Verdict, category: ScamCategory, tactics: set[Tactic], user_affected: bool) -> list[str]:
        if verdict == Verdict.SAFE:
            return [
                "No warning signs were found in this message. Still, never share OTPs, UPI PINs or passwords with anyone.",
                "If anything about it feels wrong, contact the organisation using the number or app you already trust.",
            ]
        actions: list[str] = []
        if user_affected:
            actions += [
                "Call your bank on the number printed on your card or passbook to block your card, UPI and net banking.",
            ]
        actions += [
            "Do not click links, call numbers or reply to this message.",
            "Never share an OTP, UPI PIN, password or card details. Banks, the RBI, police and government offices never ask for them.",
        ]
        specific = {
            ScamCategory.REMOTE_ACCESS_SCAM: "Do not install AnyDesk, TeamViewer or any screen-sharing app at a caller's request; uninstall it if you already did.",
            ScamCategory.MALICIOUS_APP: "Do not install APK files or apps sent over WhatsApp/SMS; only use the official Play Store or App Store.",
            ScamCategory.UTILITY_BILL: "Electricity companies do not ask you to call a personal mobile number or pay through a link to avoid disconnection; check your bill on their official website or app.",
            ScamCategory.KYC_UPDATE: "Update KYC only at your bank branch or in the bank's official app, never through a link.",
            ScamCategory.DIGITAL_ARREST: "Police, CBI or customs never arrest anyone over a video call or ask for money to 'clear' a case. Disconnect.",
            ScamCategory.UPI_PAYMENT_FRAUD: "You never need to enter your UPI PIN or scan a QR code to receive money.",
            ScamCategory.QR_CODE_SCAM: "Scanning a QR code is only for paying money, never for receiving it.",
            ScamCategory.JOB_TASK_SCAM: "Genuine jobs never ask you to pay a fee or 'invest' to receive tasks or salary.",
            ScamCategory.INVESTMENT_TRADING_SCAM: "Guaranteed or very high returns are a hallmark of investment fraud; do not transfer money.",
            ScamCategory.LOTTERY_PRIZE: "You cannot win a lottery or prize you never entered; do not pay any 'tax' or 'fee' to claim it.",
            ScamCategory.COURIER_CUSTOMS: "Track parcels only on the courier's official website; customs never asks for payment via personal UPI IDs.",
            ScamCategory.FAKE_CUSTOMER_CARE: "Find customer-care numbers only on the company's official website or app, not via search results or messages.",
            ScamCategory.LOAN_APP_SCAM: "Use only RBI-regulated lenders; do not give unknown loan apps access to your contacts or photos.",
            ScamCategory.SEXTORTION: "Do not pay. Stop responding and keep evidence.",
            ScamCategory.EXECUTIVE_IMPERSONATION: "Confirm any payment request from a senior colleague by calling them on a number you already know; never act on WhatsApp/e-mail instructions alone.",
        }.get(category)
        if specific:
            actions.append(specific)
        if Tactic.COLLECT_REQUEST_PIN in tactics and category != ScamCategory.UPI_PAYMENT_FRAUD:
            actions.append("You never need to enter your UPI PIN to receive money.")
        actions.append("Report suspected fraud calls, SMS or WhatsApp messages on Chakshu at https://sancharsaathi.gov.in.")
        return list(dict.fromkeys(actions))

    @staticmethod
    def _escalation(inp: InvestigationInput, verdict: Verdict, score: int, harmed: bool, exposed: bool) -> EscalationRecommendation:
        if inp.triage.requires_urgent_action or harmed or exposed:
            return EscalationRecommendation(
                level=EscalationLevel.URGENT_ASSISTANCE,
                route_to_agent_3_urgent=True,
                report_to=["your bank's official helpline"],
                reasons=["The user may already have lost money or shared sensitive details."],
            )
        if verdict == Verdict.KNOWN_SCAM or score >= 50:
            return EscalationRecommendation(
                level=EscalationLevel.RECOMMEND_REPORTING,
                route_to_agent_3_urgent=False,
                report_to=["Chakshu, https://sancharsaathi.gov.in"],
                reasons=["High-risk or known scam message: reporting helps block the sender."],
            )
        if verdict == Verdict.SUSPICIOUS:
            return EscalationRecommendation(
                level=EscalationLevel.ADVISE_CAUTION,
                route_to_agent_3_urgent=False,
                reasons=["Some warning signs or unverifiable content; advise caution."],
            )
        return EscalationRecommendation(level=EscalationLevel.NONE, route_to_agent_3_urgent=False)

    @staticmethod
    def _explain(
        verdict: Verdict, score: int, confidence: float, factors: list[RiskFactor], ev: InvestigationEvidence, contradictions: list[str]
    ) -> str:
        head = {
            Verdict.KNOWN_SCAM: "This matches a known scam pattern backed by stored intelligence.",
            Verdict.SUSPICIOUS: "This message shows warning signs or could not be verified.",
            Verdict.SAFE: "No warning signs were found in this message.",
        }[verdict]
        parts = [head, f"Risk {score}/100, confidence {confidence:.0%}."]
        if verdict == Verdict.SAFE:
            reassuring = [f.label for f in factors if f.points < 0][:2]
            if reassuring:
                parts.append("Reassuring signs: " + "; ".join(reassuring) + ".")
        else:
            top = [f for f in sorted(factors, key=lambda f: -f.points) if f.points > 0][:3]
            if top:
                parts.append("Main reasons: " + "; ".join(f.label for f in top) + ".")
        if ev.evidence:
            official = sum(1 for e in ev.evidence if e.verification_status == VerificationStatus.OFFICIAL)
            parts.append(f"Related intelligence: {len(ev.evidence)} item(s), {official} from official sources.")
        elif ev.searched_database:
            parts.append("No matching reports were found; that does not make it safe.")
        if contradictions:
            parts.append("Note: " + contradictions[0])
        return " ".join(parts)[:1500]
