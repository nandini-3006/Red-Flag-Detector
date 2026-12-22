"""IN SIMPLE WORDS:
Decides which support team gets a case, using fixed rules: same industry, then a team that specialises in the scam category. Ties are broken by team code,
so the same case always goes to the same team. If no team fits, the case goes to GENERAL_SUPPORT.
It also creates the SIMULATED hackathon demo teams and demo agents (not real bank or government desks).
FLOW: case (industry, category) -> active teams of that industry
      -> keep category match (or no category list) -> best score -> lowest code  |  none -> GENERAL_SUPPORT
WHAT'S INSIDE (technical, in easy words):
- route_case(session, industry, scam_category) -> RoutingDecision(team, rule, candidates, reason)
  score = 1 for a category specialisation, else 0. The user's location is not collected or used; teams left over
  from the old state-based routing (region other than ALL) get no new cases.
  Priority does NOT influence the team; it only orders the queue.
- ensure_demo_seed(session) -> int: inserts missing DEMO_* teams, GENERAL_SUPPORT and demo agents (idempotent,
  matched by code / handle; existing rows are never overwritten). Returns how many rows were added.
- DEMO_TEAMS / DEMO_AGENTS: the seed data. Every demo team name starts with "[DEMO]".
- GENERAL_SUPPORT: the fallback team code.
Used by services/support_case_service.py (new cases, reroutes) and routes/support.py (seed on first use)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import SupportAgent, SupportTeam

logger = logging.getLogger(__name__)

GENERAL_SUPPORT = "GENERAL_SUPPORT"

_DEMO_NOTE = "SIMULATED hackathon demo team. Not connected to any real bank, telecom operator or government agency."

# (code, name, industry, categories)
DEMO_TEAMS: list[tuple[str, str, str, list[str]]] = [
    (GENERAL_SUPPORT, "[DEMO] General Support Desk", "general", []),
    ("DEMO_BANKING_ALL", "[DEMO] Banking & Payments Fraud Desk - All India", "banking_finance", []),
    ("DEMO_BANKING_UPI_ALL", "[DEMO] UPI & QR Payment Fraud Desk - All India", "banking_finance",
     ["upi_payment_fraud", "qr_code_scam", "otp_credential_theft"]),
    ("DEMO_TELECOM_ALL", "[DEMO] Telecom & Internet Fraud Desk - All India", "telecom_internet", []),
    ("DEMO_UTILITIES_ALL", "[DEMO] Utilities (Electricity/Gas/Water) Desk - All India", "utilities", []),
    ("DEMO_JOBS_ALL", "[DEMO] Jobs & Employment Fraud Desk - All India", "jobs_employment", []),
    ("DEMO_GOV_ALL", "[DEMO] Government Impersonation Desk - All India", "government_services", []),
    ("DEMO_GOV_DIGITAL_ARREST", "[DEMO] Digital Arrest Response Desk - All India", "government_services",
     ["digital_arrest"]),
    ("DEMO_ECOM_ALL", "[DEMO] E-commerce & Delivery Fraud Desk - All India", "ecommerce_delivery", []),
    ("DEMO_INVEST_ALL", "[DEMO] Investment & Crypto Fraud Desk - All India", "investment_crypto", []),
    ("DEMO_SOCIAL_ALL", "[DEMO] Social Media & Messaging Abuse Desk - All India", "social_media_messaging", []),
]

# (handle, display name, team code, role)
DEMO_AGENTS: list[tuple[str, str, str | None, str]] = [
    ("demo.supervisor", "[DEMO] Supervisor", GENERAL_SUPPORT, "supervisor"),
    ("demo.general1", "[DEMO] General Agent 1", GENERAL_SUPPORT, "agent"),
    ("demo.bank1", "[DEMO] Banking Agent 1", "DEMO_BANKING_ALL", "agent"),
    ("demo.upi1", "[DEMO] UPI Agent 1", "DEMO_BANKING_UPI_ALL", "agent"),
    ("demo.telecom1", "[DEMO] Telecom Agent 1", "DEMO_TELECOM_ALL", "agent"),
    ("demo.utilities1", "[DEMO] Utilities Agent 1", "DEMO_UTILITIES_ALL", "agent"),
    ("demo.jobs1", "[DEMO] Jobs Agent 1", "DEMO_JOBS_ALL", "agent"),
    ("demo.gov1", "[DEMO] Government Desk Agent 1", "DEMO_GOV_ALL", "agent"),
    ("demo.arrest1", "[DEMO] Digital Arrest Agent 1", "DEMO_GOV_DIGITAL_ARREST", "agent"),
    ("demo.ecom1", "[DEMO] E-commerce Agent 1", "DEMO_ECOM_ALL", "agent"),
    ("demo.invest1", "[DEMO] Investment Agent 1", "DEMO_INVEST_ALL", "agent"),
    ("demo.social1", "[DEMO] Social Media Agent 1", "DEMO_SOCIAL_ALL", "agent"),
]


@dataclass
class RoutingDecision:
    team: SupportTeam
    rule: str  # "industry+category" | "industry" | "fallback"
    reason: str
    candidates: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"team_code": self.team.code, "rule": self.rule, "reason": self.reason, "candidates": self.candidates}


def ensure_demo_seed(session: Session) -> int:
    """Insert missing demo teams/agents. Never updates or deletes existing rows (admins may have edited them)."""
    added = 0
    existing_teams = {t.code: t for t in session.execute(select(SupportTeam)).scalars()}
    for code, name, industry, categories in DEMO_TEAMS:
        if code in existing_teams:
            continue
        team = SupportTeam(
            code=code, name=name, industry=industry, region="ALL", categories=categories,
            description=_DEMO_NOTE, is_demo=True, active=True,
        )
        session.add(team)
        existing_teams[code] = team
        added += 1
    session.flush()
    existing_agents = set(session.execute(select(SupportAgent.handle)).scalars())
    for handle, display, team_code, role in DEMO_AGENTS:
        if handle in existing_agents:
            continue
        team = existing_teams.get(team_code) if team_code else None
        session.add(SupportAgent(handle=handle, display_name=display, team_id=team.id if team else None, role=role, is_demo=True))
        added += 1
    if added:
        session.flush()
        logger.info("support_demo_seed_added rows=%d", added)
    return added


def _general(session: Session) -> SupportTeam:
    team = session.execute(select(SupportTeam).where(SupportTeam.code == GENERAL_SUPPORT)).scalar_one_or_none()
    if team is None:  # the fallback must always exist, even if seeding was disabled
        team = SupportTeam(code=GENERAL_SUPPORT, name="General Support Desk", industry="general", region="ALL",
                           categories=[], description="Fallback queue for unmatched cases.", is_demo=False)
        session.add(team)
        session.flush()
    return team


def route_case(session: Session, industry: str, scam_category: str | None) -> RoutingDecision:
    teams = session.execute(
        select(SupportTeam).where(SupportTeam.active.is_(True), SupportTeam.industry == industry, SupportTeam.region == "ALL")
    ).scalars().all()
    scored: list[tuple[int, str, SupportTeam, str]] = []
    for team in teams:
        if team.code == GENERAL_SUPPORT:
            continue
        cats = list(team.categories or [])
        if cats and (scam_category not in cats):
            continue
        cat_pts = 1 if cats else 0
        rule = "industry" + ("+category" if cat_pts else "")
        scored.append((cat_pts, team.code, team, rule))
    candidates = [{"team_code": code, "score": score, "rule": rule} for score, code, _, rule in sorted(scored, key=lambda x: (-x[0], x[1]))]
    if not scored:
        team = _general(session)
        return RoutingDecision(
            team=team,
            rule="fallback",
            reason=f"no active team for industry={industry} category={scam_category}",
            candidates=[],
        )
    best = sorted(scored, key=lambda x: (-x[0], x[1]))[0]
    tie = [c for c in candidates if c["score"] == best[0]]
    reason = f"industry={industry}, category={scam_category}: best score {best[0]}"
    if len(tie) > 1:
        reason += f"; {len(tie)} teams tied, chose lowest code"
    return RoutingDecision(team=best[2], rule=best[3], reason=reason, candidates=candidates)
