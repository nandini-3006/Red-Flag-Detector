"""IN SIMPLE WORDS:
A command a developer runs by hand to fill the support dashboard with 8 clearly-labelled DEMO cases. It does
this the honest way: it sends scripted WhatsApp-style messages through the REAL Agent 3 pipeline (so Agent 1,
Agent 2, Panic Mode, routing and the support case all really run), then performs human actions (claim, notes,
status...) through the same code the support API uses. No hand-made database rows. DEVELOPMENT ONLY.
FLOW: APP_ENV=production? -> refuse | create tables -> count intel rows -> for each scenario: case already
      exists? skip : send messages via Agent3Service.handle -> apply human actions (CaseActions)
      -> count intel rows again (must be unchanged) -> print summary
WHAT'S INSIDE (technical, in easy words):
- Commands:
    python -m app.demo.seed_support                # seed (idempotent: existing demo scenarios are skipped)
    python -m app.demo.seed_support --list         # show what exists, change nothing
    python -m app.demo.seed_support --use-gemini   # let Agent 1/2/3 call Gemini (default: rules only)
    docker compose exec api python -m app.demo.seed_support
- SCENARIOS: 8 Scenario dataclasses (UPI loss, fake KYC, electricity APK, job/task, digital arrest, SIM swap,
  marketplace QR, vague escalation), each with messages and the human steps to apply.
- _existing_case(): idempotency check (same salted conversation key as a real chat); _run_conversation():
  deterministic message ids demo-<slug>-<n>, so a half-finished run resumes without duplicates;
  _apply_human_actions(): claim / priority / notes / incident edit / status through CaseActions.
- Safety: refuses when APP_ENV=production (exit 2); never runs at start-up; demo chats use channel "demo" and
  user ids "demo-user-<scenario>" (stored only as salted hashes); cases get is_demo=True + a "demo_seed" audit
  event and the dashboard shows a DEMO badge. Agent 2 only READS intelligence: the intel_records /
  user_observations / scam_campaigns counts are compared before and after (exit 3 if any changed)."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass, field

from sqlalchemy import func, select

from app.config import Settings, get_settings

logger = logging.getLogger("app.demo.seed_support")

DEMO_CHANNEL = "demo"


@dataclass
class Scenario:
    slug: str
    title: str
    messages: list[str]
    # Human follow-up, applied with CaseActions after the conversation:
    claim: bool = False  # claimed by the first agent of the routed team
    status: str | None = None  # final status: IN_PROGRESS / RESOLVED
    priority: tuple[str, str] | None = None  # (priority, reason)
    notes: list[str] = field(default_factory=list)
    incident: dict | None = None  # IncidentUpdate fields
    resolution: str = ""


SCENARIOS: list[Scenario] = [
    Scenario(
        slug="upi-loss",
        title="UPI fraud with financial loss",
        messages=[
            "Kisi ne bola paise receive karne ke liye UPI PIN daalo, maine QR scan karke PIN daal diya. Ab mere HDFC account se Rs 45,000 kat gaye. Please help",
            "UPI se gaye, PhonePe app se",
            "HDFC Bank",
            "UTR 412398765432",
            "aaj dopahar 2 baje",
        ],
        claim=True, status="IN_PROGRESS",
        notes=["[DEMO] Called user back via bot. Advised 1930 complaint; bank dispute raised for UTR ending 5432."],
    ),
    Scenario(
        slug="fake-kyc",
        title="Fake KYC message with link",
        messages=[
            "Dear SBI customer, your YONO account will be blocked today. Update your PAN KYC immediately: http://sbi-yono-kyc-update.top/login",
            "Is this real? I opened the link and typed my username. I want to talk to a human",
        ],
    ),
    Scenario(
        slug="electricity-apk",
        title="Electricity disconnection APK scam",
        messages=[
            "Dear Consumer, your electricity power will be disconnected tonight at 9.30 pm because your previous month bill was not updated. Download MSEB Bill Update app http://bit.ly/mseb-update-apk and call 9123400000",
            "Maine woh app install kar liya aur uske baad mere account se Rs 12,000 kat gaye",
            "UPI",
        ],
        claim=True, status="IN_PROGRESS",
        priority=("critical", "[DEMO] Remote-access APK still installed on the user's phone"),
        notes=["[DEMO] Asked user to uninstall the APK, switch off mobile data and call the bank to freeze UPI."],
    ),
    Scenario(
        slug="task-job",
        title="Fake job / task scam",
        messages=[
            "I joined a Telegram part time job, rate hotels and earn. First they paid 150, then I paid Rs 8,000 to unlock VIP tasks and now they want 20,000 more. I lost my money",
            "UPI",
            "skip",
        ],
        claim=True, status="RESOLVED",
        notes=["[DEMO] Complaint filed on cybercrime.gov.in by the user; acknowledgement shared in chat."],
        resolution="[DEMO] User filed the 1930 / cybercrime.gov.in complaint; no further action from support.",
    ),
    Scenario(
        slug="digital-arrest",
        title="Digital arrest / government impersonation",
        messages=[
            "Sir, this is Narcotics Control Bureau. Your Aadhaar is linked to a money laundering case. You are under digital arrest. Join WhatsApp video call now, police and CBI officers will question you. Do not tell anyone. Transfer Rs 2,50,000 to the RBI safe account for verification.",
            "They kept me on video call for 3 hours and I already transferred Rs 50,000. Please help me",
        ],
        claim=True, status="IN_PROGRESS",
        incident={"bank_or_provider": "[DEMO] State Bank of India", "payment_method": "IMPS / bank transfer"},
        notes=["[DEMO] User is safe and off the call. Explained that no agency conducts 'digital arrest'."],
    ),
    Scenario(
        slug="sim-swap",
        title="Telecom / SIM fraud",
        messages=[
            "Airtel executive called for eSIM upgrade and I shared the OTP. Now my SIM has no network and I got bank OTP messages I did not request. My account is hacked",
        ],
    ),
    Scenario(
        slug="ecommerce-qr",
        title="Suspicious e-commerce payment",
        messages=[
            "A buyer on OLX says he will pay for my sofa but first I must scan his QR code and enter my UPI PIN to receive Rs 15,000. Is this safe?",
            "Can I talk to a person about this?",
        ],
        priority=("medium", "[DEMO] No money lost; user only wants confirmation"),
    ),
    Scenario(
        slug="incomplete-escalation",
        title="Human escalation with incomplete evidence",
        messages=[
            "Something wrong happened with my account, I am not sure what. I want to talk to a human",
        ],
    ),
]


def _intel_counts(session) -> dict[str, int]:
    from app.db.models import ScamCampaign, ScamIntelRecord, SuspiciousIndicator, UserObservation

    return {
        m.__tablename__: int(session.execute(select(func.count()).select_from(m)).scalar_one())
        for m in (ScamIntelRecord, UserObservation, ScamCampaign, SuspiciousIndicator)
    }


def _demo_settings(base: Settings, use_gemini: bool) -> Settings:
    update = {"support_cases_enabled": True, "agent3_enabled": True, "agent3_run_investigation": True}
    if not use_gemini:
        update.update({"gemini_api_key": None, "agent3_use_gemini": False, "investigation_use_gemini": False})
    return base.model_copy(update=update)


def _existing_case(session, settings: Settings, slug: str):
    from app.db.models import Conversation, SupportCase
    from app.services.conversation_store import conversation_identity

    key, _ = conversation_identity(settings, f"demo-user-{slug}", None, DEMO_CHANNEL)
    conv = session.execute(select(Conversation).where(Conversation.conversation_key == key)).scalar_one_or_none()
    if conv is None:
        return None, None
    case = session.execute(
        select(SupportCase).where(SupportCase.conversation_id == conv.id).order_by(SupportCase.id.desc()).limit(1)
    ).scalar_one_or_none()
    return conv, case


def _run_conversation(service, sc: Scenario) -> int | None:
    from app.schemas.agent3 import Agent3Input

    case_id = None
    for i, text in enumerate(sc.messages, start=1):
        result = service.handle(
            Agent3Input(
                message=text,
                user_id=f"demo-user-{sc.slug}",
                message_id=f"demo-{sc.slug}-{i}",
                channel=DEMO_CHANNEL,
                request_id=f"demo-{sc.slug}-{i}"[:64],
            )
        )
        if not result.persisted:
            raise RuntimeError(f"{sc.slug}: message {i} was not persisted ({result.notes})")
        if result.support_case:
            case_id = result.support_case["id"]
        logger.info("demo_message scenario=%s n=%d action=%s case=%s", sc.slug, i, result.action.value, case_id)
    return case_id


def _apply_human_actions(session, case_id: int, sc: Scenario) -> list[str]:
    from app.db.models import CaseEvent, SupportAgent, SupportCase
    from app.schemas.support import CasePriority, CaseStatus, IncidentUpdate
    from app.services.support_case_service import CaseActions

    done: list[str] = []
    case = session.get(SupportCase, case_id)
    case.is_demo = True
    session.add(CaseEvent(case_id=case.id, actor="demo-seed", event_type="demo_seed", details={"scenario": sc.slug, "title": sc.title}))
    supervisor = session.execute(select(SupportAgent).where(SupportAgent.handle == "demo.supervisor")).scalar_one()
    team_agent = session.execute(
        select(SupportAgent)
        .where(SupportAgent.team_id == case.team_id, SupportAgent.active.is_(True), SupportAgent.role == "agent")
        .order_by(SupportAgent.handle)
        .limit(1)
    ).scalar_one_or_none()
    owner = team_agent or supervisor
    if sc.claim:
        CaseActions(session, owner).claim(case.id)
        done.append(f"claimed by {owner.handle}")
    if sc.incident:
        CaseActions(session, supervisor).update_incident(case.id, IncidentUpdate(**sc.incident))
        done.append("incident updated")
    if sc.priority:
        actor = owner if case.assigned_agent_id == owner.id else supervisor
        CaseActions(session, actor).set_priority(case.id, CasePriority(sc.priority[0]), sc.priority[1])
        done.append(f"priority {sc.priority[0]}")
    for note in sc.notes:
        actor = owner if case.assigned_agent_id == owner.id else supervisor
        CaseActions(session, actor).add_note(case.id, note)
        done.append("note")
    if sc.status == CaseStatus.RESOLVED.value:
        actor = owner if case.assigned_agent_id == owner.id else supervisor
        CaseActions(session, actor).set_status(case.id, CaseStatus.RESOLVED, sc.resolution or "[DEMO] resolved")
        done.append("resolved")
    return done


def seed(*, use_gemini: bool = False, list_only: bool = False) -> int:
    base = get_settings()
    if base.app_env.strip().lower() in ("production", "prod"):
        print("REFUSED: APP_ENV is production. Demo data is for development and demos only.", file=sys.stderr)
        return 2
    from app.intelligence.runtime import get_runtime

    runtime = get_runtime()
    if runtime.db is None:
        print(f"REFUSED: no database configured ({runtime.db_error}).", file=sys.stderr)
        return 2
    db = runtime.db
    db.init_schema()  # idempotent: create missing tables / nullable columns (same as API startup)
    settings = _demo_settings(base, use_gemini)

    with db.session() as s:
        from app.services.case_routing_service import ensure_demo_seed

        ensure_demo_seed(s)
        before = _intel_counts(s)
        existing = {sc.slug: _existing_case(s, settings, sc.slug)[1] for sc in SCENARIOS}
    if list_only:
        for sc in SCENARIOS:
            case = existing[sc.slug]
            print(f"{sc.slug:22} {'case ' + str(case.id) + ' ' + case.status if case else 'not seeded'}")
        return 0

    from app.agents.triage_agent import TriageAgent
    from app.services.agent3_service import Agent3Service
    from app.services.conversation_store import ConversationStore
    from app.services.investigation_service import InvestigationService

    service = Agent3Service(
        settings,
        triage_agent=TriageAgent(settings),
        investigation_service=InvestigationService(settings, runtime),
        store=ConversationStore(db, settings),
    )
    failures = 0
    for sc in SCENARIOS:
        if existing[sc.slug] is not None:
            print(f"skip   {sc.slug:22} case {existing[sc.slug].id} already exists")
            continue
        try:
            case_id = _run_conversation(service, sc)
            if case_id is None:
                print(f"FAIL   {sc.slug:22} the conversation did not escalate to a support case")
                failures += 1
                continue
            with db.session() as s:
                done = _apply_human_actions(s, case_id, sc)
            print(f"seeded {sc.slug:22} case {case_id} ({', '.join(done) or 'left NEW'})")
        except Exception as exc:  # noqa: BLE001
            logger.exception("demo_seed_failed scenario=%s", sc.slug)
            print(f"FAIL   {sc.slug:22} {type(exc).__name__}: {exc}")
            failures += 1

    with db.session() as s:
        after = _intel_counts(s)
    if after != before:
        print(f"ERROR: intelligence tables changed during seeding: {before} -> {after}", file=sys.stderr)
        return 3
    print(f"intelligence tables unchanged: {after}")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed DEMO support cases (development only).")
    parser.add_argument("--use-gemini", action="store_true", help="let the agents call Gemini (default: rules only)")
    parser.add_argument("--list", action="store_true", help="show which demo scenarios exist; change nothing")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    return seed(use_gemini=args.use_gemini, list_only=args.list)


if __name__ == "__main__":
    raise SystemExit(main())
