"""IN SIMPLE WORDS:
Case notifications and follow-ups. When something happens to a support case (created, a human is assigned, a
human writes to the user, the case is being investigated, the case is resolved) this writes ONE message for the
user into an outbox table (case_notifications). About 24 hours after a case is created it asks the user a
follow-up question that fits their case (money back? still getting threats? SIM restored? ...), sends at most one
reminder, records the user's answer on the case, passes "I still need help" to the case's team and stops after
resolution or when the user says "stop". Nothing is sent to WhatsApp here: n8n picks pending messages from the
outbox and "delivers" them (today simulated; Kipps / WhatsApp can replace that one step later).
FLOW (events):    case change (support_case_service) -> queue(...) in the same transaction -> outbox row (pending)
                  -> n8n: claim_pending -> deliver (simulated) -> mark_delivered
FLOW (follow-up): case created -> follow_up.status=scheduled, due in FOLLOW_UP_FIRST_HOURS
                  -> n8n calls run_due every few minutes -> due? queue question (awaiting_reply)
                  -> no answer after FOLLOW_UP_REMINDER_HOURS -> one reminder -> still none -> no_response
                  -> user answers in the chat -> Agent 3 (graph/nodes.py) -> record_reply: ok | help | opt_out
WHAT'S INSIDE (technical, in easy words):
- EVENTS / TEMPLATES: the 6 user notifications (+ follow-up reminder), in all six languages (mr / ta / bn: indic_texts.py).
- choose_question(case) -> question id: by scam category, industry and whether money was lost
  (FOLLOW_UP_QUESTIONS; a money question is asked only when the case shows money was lost).
- queue(session, case, event, dedupe_key, ...) -> CaseNotification | None: None when that dedupe_key exists,
  so a repeated event (double click, retry, two n8n runs) never produces a second message.
- on_case_created / on_assigned / on_status / human_reply: called by support_case_service.
- run_due(session, settings, now) -> counts: sends due follow-ups / reminders, closes unanswered ones.
- classify_reply(text, yes_means) -> "ok" | "help" | "opt_out" | None and record_reply(...): used by Agent 3.
- claim_pending / mark_delivered / mark_failed: the n8n delivery loop (routes/automation.py).
- preview(case) and simulate(session, case, event): test interface only; simulated rows never change a case.
Used by services/support_case_service.py, graph/nodes.py (follow-up replies) and routes/automation.py."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from app.config import Settings, get_settings
from app.db.models import CaseEvent, CaseNotification, Conversation, SupportAgent, SupportCase, SupportTeam, as_utc
from app.services import agent3_messages as M
from app.services.conversation_store import kipps_contact_code
from app.services.indic_texts import FOLLOW_UPS, NOTIFICATIONS, add_indic
from app.utils.reply_words import NO_RE, YES_RE
from app.utils.secret_redaction import redact_secrets

logger = logging.getLogger(__name__)

EVENTS = ("case_created", "human_assigned", "human_response", "status_changed", "case_resolved", "follow_up_due")
ALL_EVENTS = EVENTS + ("follow_up_reminder",)

TEMPLATES: dict[str, dict[str, str]] = {
    "case_created": {
        "en": "📁 Your complaint support case has been registered. Case ID: *{ref}*.",
        "hinglish": "📁 Aapka complaint support case register ho gaya hai. Case ID: *{ref}*.",
        "hi": "📁 आपका शिकायत सपोर्ट केस दर्ज हो गया है। केस ID: *{ref}*।",
    },
    "human_assigned": {
        "en": "🙋 A support representative has been assigned to your case *{ref}*.",
        "hinglish": "🙋 Aapke case *{ref}* par ek support representative assign ho gaya hai.",
        "hi": "🙋 आपके केस *{ref}* पर एक सपोर्ट प्रतिनिधि नियुक्त किया गया है।",
    },
    "human_response": {
        "en": "💬 You have received an update on your case *{ref}*:\n\n{message}",
        "hinglish": "💬 Aapke case *{ref}* par ek update aaya hai:\n\n{message}",
        "hi": "💬 आपके केस *{ref}* पर एक अपडेट आया है:\n\n{message}",
    },
    "status_changed": {
        "en": "🔎 Your case *{ref}* is now being investigated.",
        "hinglish": "🔎 Aapke case *{ref}* ki ab jaanch ho rahi hai.",
        "hi": "🔎 आपके केस *{ref}* की अब जाँच हो रही है।",
    },
    "case_resolved": {
        "en": "✅ Your support case *{ref}* has been marked resolved. If you still need help, just reply here.",
        "hinglish": "✅ Aapka support case *{ref}* resolved mark ho gaya hai. Agar abhi bhi madad chahiye to yahin reply karein.",
        "hi": "✅ आपका सपोर्ट केस *{ref}* हल के रूप में चिह्नित हो गया है। अगर अभी भी मदद चाहिए तो यहीं जवाब दें।",
    },
    "follow_up_due": {
        "en": "👋 We're checking whether you still need assistance with case *{ref}*.\n\n{question}\n\nReply *stop* to stop these follow-up messages.",
        "hinglish": "👋 Hum jaanna chahte hain ki kya aapko case *{ref}* mein abhi bhi madad chahiye.\n\n{question}\n\nYe follow-up band karne ke liye *stop* likhein.",
        "hi": "👋 हम जानना चाहते हैं कि क्या आपको केस *{ref}* में अभी भी मदद चाहिए।\n\n{question}\n\nये फ़ॉलो-अप बंद करने के लिए *stop* लिखें।",
    },
    "follow_up_reminder": {
        "en": "👋 Reminder about case *{ref}*: {question}\n\nReply *stop* to stop these follow-up messages.",
        "hinglish": "👋 Case *{ref}* ke baare mein yaad dila rahe hain: {question}\n\nBand karne ke liye *stop* likhein.",
        "hi": "👋 केस *{ref}* के बारे में याद दिला रहे हैं: {question}\n\nबंद करने के लिए *stop* लिखें।",
    },
}

# Follow-up questions. yes_means: what a plain "yes" tells us ("ok" = things are fine, "help" = still needs help).
FOLLOW_UP_QUESTIONS: dict[str, dict] = {
    "money_back": {"yes_means": "ok", "text": {
        "en": "Have you received your money back?",
        "hinglish": "Kya aapko aapka paisa wapas mil gaya?",
        "hi": "क्या आपको आपका पैसा वापस मिल गया?"}},
    "threats": {"yes_means": "help", "text": {
        "en": "Are you still receiving threats or calls from them?",
        "hinglish": "Kya aapko abhi bhi unke dhamki bhare call ya message aa rahe hain?",
        "hi": "क्या आपको अभी भी उनकी धमकी भरे कॉल या मैसेज आ रहे हैं?"}},
    "gov_contact": {"yes_means": "help", "text": {
        "en": "Has anyone claiming to be from a government office or the police contacted you again?",
        "hinglish": "Kya kisi ne sarkari office ya police ke naam par aapse dobara sampark kiya?",
        "hi": "क्या किसी ने सरकारी दफ़्तर या पुलिस के नाम पर आपसे दोबारा संपर्क किया?"}},
    "recruiter": {"yes_means": "help", "text": {
        "en": "Has the recruiter contacted you again or asked you for more money?",
        "hinglish": "Kya recruiter ne aapse dobara sampark kiya ya aur paise maange?",
        "hi": "क्या भर्ती करने वाले ने आपसे दोबारा संपर्क किया या और पैसे माँगे?"}},
    "sim_restored": {"yes_means": "ok", "text": {
        "en": "Has your SIM or mobile service been restored?",
        "hinglish": "Kya aapka SIM ya mobile service wapas chalu ho gaya?",
        "hi": "क्या आपकी सिम या मोबाइल सेवा फिर से चालू हो गई?"}},
    "utility_verified": {"yes_means": "ok", "text": {
        "en": "Have you verified the message with your official provider (bill, website or official app)?",
        "hinglish": "Kya aapne message ko apne official provider (bill, website ya official app) se verify kar liya?",
        "hi": "क्या आपने मैसेज को अपने आधिकारिक प्रदाता (बिल, वेबसाइट या आधिकारिक ऐप) से जाँच लिया?"}},
    "order_refund": {"yes_means": "ok", "text": {
        "en": "Did you receive your order or refund?",
        "hinglish": "Kya aapko aapka order ya refund mil gaya?",
        "hi": "क्या आपको आपका ऑर्डर या रिफ़ंड मिल गया?"}},
    "account_secured": {"yes_means": "ok", "text": {
        "en": "Have you secured your account (changed passwords / PIN, blocked the card or UPI, removed unknown apps)?",
        "hinglish": "Kya aapne apna account secure kar liya (password / PIN badla, card ya UPI block kiya, anjaan apps hataye)?",
        "hi": "क्या आपने अपना खाता सुरक्षित कर लिया (पासवर्ड / पिन बदला, कार्ड या UPI ब्लॉक किया, अनजान ऐप हटाए)?"}},
    "invest_again": {"yes_means": "help", "text": {
        "en": "Have they asked you to invest or pay again?",
        "hinglish": "Kya unhone aapse dobara invest ya payment karne ko kaha?",
        "hi": "क्या उन्होंने आपसे दोबारा निवेश या भुगतान करने को कहा?"}},
    "general": {"yes_means": "help", "text": {
        "en": "Do you still need help with this case?",
        "hinglish": "Kya aapko is case mein abhi bhi madad chahiye?",
        "hi": "क्या आपको इस केस में अभी भी मदद चाहिए?"}},
}

add_indic(TEMPLATES, NOTIFICATIONS)
add_indic({key: q["text"] for key, q in FOLLOW_UP_QUESTIONS.items()}, FOLLOW_UPS)

_CATEGORY_QUESTION = {
    "digital_arrest": "threats", "sextortion": "threats",
    "government_impersonation": "gov_contact", "courier_customs": "gov_contact",
    "job_task_scam": "recruiter",
    "sim_swap": "sim_restored",
    "utility_bill": "utility_verified",
    "marketplace_scam": "order_refund", "refund_scam": "order_refund",
    "otp_credential_theft": "account_secured", "remote_access_scam": "account_secured",
    "malicious_app": "account_secured", "phishing_link": "account_secured", "kyc_update": "account_secured",
    "investment_trading_scam": "invest_again", "crypto_scam": "invest_again",
}
# Categories / industries where "did you get your money back?" is THE question once money was lost.
_MONEY_CATEGORIES = {
    "upi_payment_fraud", "qr_code_scam", "bank_impersonation", "fake_customer_care", "otp_credential_theft",
    "remote_access_scam", "kyc_update", "phishing_link", "loan_app_scam", "lottery_prize", "executive_impersonation",
    "investment_trading_scam", "crypto_scam", "romance_matrimony",
}
_INDUSTRY_QUESTION = {
    "telecom_internet": "sim_restored", "utilities": "utility_verified", "jobs_employment": "recruiter",
    "government_services": "gov_contact", "ecommerce_delivery": "order_refund", "investment_crypto": "invest_again",
    "banking_finance": "account_secured",
}


def _lang(case: SupportCase) -> str:
    return M.lang_key((case.contact or {}).get("language"))


def _ref(case: SupportCase) -> str:
    from app.services.support_case_service import case_ref

    return case_ref(case.id)


def _iso(dt: datetime) -> str:
    return as_utc(dt).isoformat()


def _parse(value: str | None) -> datetime | None:
    return as_utc(datetime.fromisoformat(value)) if value else None


def money_lost(case: SupportCase) -> bool:
    """True only when the case shows an actual loss (Panic Mode amount or complaint amount), never assumed."""
    collected = (case.panic or {}).get("collected") or {}
    amount = (collected.get("amount_lost") or {}).get("value") or (case.complaint_draft or {}).get("amount") or ""
    amount = str(amount).strip().lower()
    return bool(amount) and amount not in ("none", "0", "₹0", "no", "nil") and any(c.isdigit() for c in amount)


def choose_question(case: SupportCase) -> str:
    category, industry = case.scam_category or "unknown", case.industry or "general"
    if money_lost(case) and (category in _MONEY_CATEGORIES or (category in ("unknown", "other") and industry == "banking_finance")):
        return "money_back"
    if category in _CATEGORY_QUESTION:
        return _CATEGORY_QUESTION[category]
    if industry in _INDUSTRY_QUESTION:
        return _INDUSTRY_QUESTION[industry]
    return "money_back" if money_lost(case) else "general"


def question_text(question_id: str, lang: str) -> str:
    q = FOLLOW_UP_QUESTIONS.get(question_id) or FOLLOW_UP_QUESTIONS["general"]
    return q["text"].get(lang) or q["text"]["en"]


def render(case: SupportCase, event: str, *, message: str = "", question_id: str | None = None) -> str:
    lang = _lang(case)
    template = TEMPLATES[event].get(lang) or TEMPLATES[event]["en"]
    question = question_text(question_id or choose_question(case), lang)
    return template.format(ref=_ref(case), message=message, question=question)


# ---------------------------------------------------------------- outbox


def queue(
    session: Session, case: SupportCase, event: str, *, dedupe_key: str, text: str | None = None,
    simulated: bool = False, **render_args,
) -> CaseNotification | None:
    """Write one pending notification. Returns None (nothing written) when dedupe_key already exists."""
    if session.execute(select(CaseNotification.id).where(CaseNotification.dedupe_key == dedupe_key)).first():
        return None
    row = CaseNotification(
        case_id=case.id, conversation_id=case.conversation_id, event=event, dedupe_key=dedupe_key[:120],
        text=text if text is not None else render(case, event, **render_args), language=_lang(case),
        simulated=simulated, status="pending",
    )
    try:
        with session.begin_nested():  # a parallel request with the same key: the unique constraint wins, no error
            session.add(row)
            session.flush()
    except IntegrityError:
        return None
    logger.info("case_notification_queued case_id=%s event=%s simulated=%s", case.id, event, simulated)
    return row


def _event(session: Session, case: SupportCase, actor: str, event_type: str, **details) -> None:
    session.add(CaseEvent(case_id=case.id, actor=actor[:64], event_type=event_type, details=details))


def _set_fu(case: SupportCase, **changes) -> dict:
    case.follow_up = {**(case.follow_up or {}), **changes}  # new dict: SQLAlchemy sees the JSON change
    return case.follow_up


def _resolved_rounds(session: Session, case: SupportCase) -> int:
    return session.execute(
        select(func.count(CaseNotification.id)).where(
            CaseNotification.case_id == case.id, CaseNotification.event == "case_resolved",
            CaseNotification.simulated.is_(False),
        )
    ).scalar_one()


def schedule_follow_up(case: SupportCase, settings: Settings, now: datetime, *, round_no: int = 1) -> None:
    if not settings.follow_up_enabled:
        return
    case.follow_up = {
        "status": "scheduled", "round": round_no, "due_at": _iso(now + timedelta(hours=settings.follow_up_first_hours)),
        "reminders_sent": 0, "question": None, "opted_out": False, "replies": list((case.follow_up or {}).get("replies") or []),
    }


# ---------------------------------------------------------------- case events (called by support_case_service)


def on_case_created(session: Session, case: SupportCase, settings: Settings, now: datetime) -> None:
    if not settings.case_notifications_enabled:
        return
    queue(session, case, "case_created", dedupe_key=f"case:{case.id}:created")
    previous = session.get(SupportCase, case.previous_case_id) if case.previous_case_id else None
    if previous is not None and (previous.follow_up or {}).get("opted_out"):
        case.follow_up = {"status": "stopped", "opted_out": True, "reason": "user opted out on an earlier case", "replies": []}
        return
    schedule_follow_up(case, settings, now)


def on_assigned(session: Session, case: SupportCase, settings: Settings, old_status: str) -> None:
    if not settings.case_notifications_enabled or case.assigned_agent_id is None:
        return
    queue(session, case, "human_assigned", dedupe_key=f"case:{case.id}:assigned:{case.assigned_agent_id}")
    if old_status != "IN_PROGRESS" and case.status == "IN_PROGRESS":
        _investigating(session, case)


def _investigating(session: Session, case: SupportCase) -> None:
    queue(session, case, "status_changed", dedupe_key=f"case:{case.id}:in_progress:{_resolved_rounds(session, case)}")


def on_status(session: Session, case: SupportCase, settings: Settings, old: str, new: str, now: datetime) -> None:
    if not settings.case_notifications_enabled:
        return
    if new == "RESOLVED":
        queue(session, case, "case_resolved", dedupe_key=f"case:{case.id}:resolved:{_iso(case.resolved_at or now)}")
        fu = case.follow_up or {}
        if fu.get("status") in ("scheduled", "awaiting_reply"):
            _set_fu(case, status="stopped", reason="case resolved", stopped_at=_iso(now))
            _event(session, case, "system", "follow_up_stopped", reason="case resolved")
    elif new == "IN_PROGRESS":
        _investigating(session, case)
        fu = case.follow_up or {}
        if old == "RESOLVED" and not fu.get("opted_out"):  # reopened: one new follow-up round
            schedule_follow_up(case, settings, now, round_no=int(fu.get("round") or 1) + 1)


def human_reply(session: Session, case: SupportCase, settings: Settings, actor: str, message: str) -> CaseNotification | None:
    """A support person writes to the user: audit event + 'You have received an update on your case'."""
    text = redact_secrets(message.strip())[:1500]
    ev = CaseEvent(case_id=case.id, actor=actor[:64], event_type="user_message_sent", details={"message": text})
    session.add(ev)
    session.flush()
    if not settings.case_notifications_enabled:
        return None
    return queue(session, case, "human_response", dedupe_key=f"case:{case.id}:reply:{ev.id}", message=text)


# ---------------------------------------------------------------- scheduled follow-ups (n8n -> run_due)


def run_due(session: Session, settings: Settings, now: datetime | None = None) -> dict:
    now = as_utc(now or datetime.now(timezone.utc))
    counts = {"checked": 0, "follow_ups_sent": 0, "reminders_sent": 0, "closed_no_response": 0}
    if not settings.follow_up_enabled:
        return counts
    cases = session.execute(select(SupportCase).where(SupportCase.status != "RESOLVED")).scalars().all()
    rem = timedelta(hours=settings.follow_up_reminder_hours)
    for case in cases:
        fu = case.follow_up or {}
        if not fu or fu.get("opted_out") or fu.get("status") not in ("scheduled", "awaiting_reply"):
            continue
        counts["checked"] += 1
        rnd = fu.get("round") or 1
        if fu["status"] == "scheduled" and (_parse(fu.get("due_at")) or now) <= now:
            qid = choose_question(case)
            if queue(session, case, "follow_up_due", dedupe_key=f"case:{case.id}:followup:{rnd}:first", question_id=qid):
                counts["follow_ups_sent"] += 1
            _set_fu(case, status="awaiting_reply", question=qid, sent_at=_iso(now), reminder_due_at=_iso(now + rem))
            _event(session, case, "system", "follow_up_sent", question=qid, round=rnd)
        elif fu["status"] == "awaiting_reply" and int(fu.get("reminders_sent") or 0) == 0 and (_parse(fu.get("reminder_due_at")) or now) <= now:
            if queue(session, case, "follow_up_reminder", dedupe_key=f"case:{case.id}:followup:{rnd}:reminder", question_id=fu.get("question")):
                counts["reminders_sent"] += 1
            _set_fu(case, reminders_sent=1, reminder_sent_at=_iso(now), close_at=_iso(now + rem))
            _event(session, case, "system", "follow_up_reminder_sent", round=rnd)
        elif fu["status"] == "awaiting_reply" and int(fu.get("reminders_sent") or 0) >= 1 and (_parse(fu.get("close_at")) or now) <= now:
            _set_fu(case, status="no_response", closed_at=_iso(now))
            _event(session, case, "system", "follow_up_no_response", round=rnd)
            counts["closed_no_response"] += 1
    return counts


# ---------------------------------------------------------------- the user's answer (Agent 3)

_F = re.IGNORECASE | re.UNICODE
_OPT_OUT_RE = re.compile(
    r"^\W*(stop|unsubscribe|opt ?out|band karo|बंद करो|बंद करें|बंद करा|थांबवा|நிறுத்து|நிறுத்துங்கள்|நிறுத்தவும்|বন্ধ করুন|থামান)\W*$"
    r"|\b(stop|no more|band karo|mat bhejo)\b.{0,25}\b(follow.?ups?|reminders?|messages?|notifications?|updates?)\b"
    r"|\b(follow.?ups?|reminders?|messages?)\b.{0,15}\b(band karo|mat bhejo|stop)\b"
    r"|\b(don'?t|do not) (message|contact|text|remind) me\b"
    r"|(मैसेज|फ़ॉलो-अप|फॉलो-अप|मेसेज).{0,15}(बंद कर|मत भेज|नका पाठव|पाठवू नका)"
    r"|செய்தி.{0,15}(நிறுத்த|அனுப்ப வேண்டாம்|அனுப்பாதீர்)|মেসেজ.{0,15}(বন্ধ কর|পাঠাবেন না)", _F)
_HELP_NEGATED_RE = re.compile(
    r"\b(not|n'?t|nahi|nahin|nhi|no)\b.{0,20}\b(resolved|solved|received|restored|back|secured|verified|mila|aaya|wapas)\b"
    r"|नहीं (मिल|आया|आए|हुआ)|मिला नहीं|मिले नहीं|मिळाल\S* नाही|मिळाले नाही|झाले नाही|झाला नाही"
    r"|கிடைக்கவில்லை|வரவில்லை|கிடைக்கல|ஆகவில்லை|পাইনি|পাই নি|আসেনি|হয়নি|ফেরত আসে নাই", _F)
_OK_RE = re.compile(
    r"\b(resolved|solved|sorted|all good|i'?m (fine|ok|okay|safe) now|no (more )?help needed|"
    r"(don'?t|do not|no) need (any )?(more )?help|got (my |the )?(money|refund|amount|order|sim) back|"
    r"received (my |the )?(money|refund|order|amount)|refund (received|mil gaya|aa gaya)|"
    r"(paisa|paise|refund|order) (wapas )?(mil|aa) gaya|sab theek)\b"
    r"|सब ठीक|(पैसा|पैसे|रिफंड) वापस मिल|वापस मिल गए|परत मिळाले|मिळाले आहेत|सगळं ठीक|सर्व ठीक|मदतीची गरज नाही"
    r"|(கிடைத்து ?விட்டது|திரும்ப(க்)? கிடைத்தது|சரியாகி ?விட்டது|உதவி தேவையில்லை|எல்லாம் சரி)"
    r"|(ফেরত পেয়েছি|পেয়ে গেছি|সব ঠিক|সমাধান হয়ে গেছে|সাহায্য লাগবে না)", _F)
_HELP_RE = re.compile(
    r"\b(need (more |some )?help|still|not yet|haven'?t|have not|no refund|nahi mila|nahi aaya|abhi bhi|abhi tak|"
    r"help me|please help|again|keep (calling|messaging|threatening)|threat\w*|madad chahiye)\b"
    r"|मदद चाहिए|अभी भी|अभी तक|धमकी|मदत हवी|अजूनही|अजून|உதவி (வேண்டும்|தேவை(?!யில்லை))|இன்னும்|மிரட்ட"
    r"|সাহায্য (চাই|দরকার|লাগবে(?! না))|এখনও|এখনো|হুমকি", _F)


def is_opt_out(text: str) -> bool:
    return bool(_OPT_OUT_RE.search(text or ""))


def classify_reply(text: str, yes_means: str) -> str | None:
    """'opt_out' | 'ok' | 'help' | None (not an answer to the follow-up)."""
    t = (text or "").strip()
    if not t:
        return None
    if is_opt_out(t):
        return "opt_out"
    if _HELP_NEGATED_RE.search(t):
        return "help"
    if _OK_RE.search(t):
        return "ok"
    if _HELP_RE.search(t):
        return "help"
    if YES_RE.match(t):
        return "ok" if yes_means == "ok" else "help"
    if NO_RE.match(t):
        return "help" if yes_means == "ok" else "ok"
    return None


def awaiting_question(follow_up: dict | None) -> dict | None:
    """The follow-up the user can answer now, or None."""
    fu = follow_up or {}
    if fu.get("opted_out") or fu.get("status") != "awaiting_reply":
        return None
    return FOLLOW_UP_QUESTIONS.get(fu.get("question") or "general") or FOLLOW_UP_QUESTIONS["general"]


def record_reply(session: Session, case: SupportCase, outcome: str, message: str, now: datetime | None = None) -> None:
    """Store the user's answer on the case. ok -> follow-up completed; help -> completed + needs_attention and an
    event for the assigned team; opt_out -> no more follow-ups for this case (and later cases of this chat)."""
    now = as_utc(now or datetime.now(timezone.utc))
    fu = case.follow_up or {}
    replies = list(fu.get("replies") or [])
    replies.append({"at": _iso(now), "outcome": outcome, "question": fu.get("question"), "text": redact_secrets(message)[:300]})
    team = session.get(SupportTeam, case.team_id) if case.team_id else None
    agent = session.get(SupportAgent, case.assigned_agent_id) if case.assigned_agent_id else None
    if outcome == "opt_out":
        _set_fu(case, status="stopped", opted_out=True, reason="user opted out", replies=replies[-10:], stopped_at=_iso(now))
        _event(session, case, "user", "follow_up_opt_out")
    elif outcome == "help":
        _set_fu(case, status="completed", needs_attention=True, replies=replies[-10:], answered_at=_iso(now))
        _event(session, case, "user", "follow_up_needs_help", team=team.code if team else None,
               assigned_agent=agent.handle if agent else None, text=redact_secrets(message)[:300])
        case.updated_at = now  # back to the top of "recently updated" for the team
    else:
        _set_fu(case, status="completed", needs_attention=False, replies=replies[-10:], answered_at=_iso(now))
        _event(session, case, "user", "follow_up_reply", outcome="ok", text=redact_secrets(message)[:300])


# ---------------------------------------------------------------- delivery loop (n8n)


def claim_pending(session: Session, limit: int, now: datetime | None = None, lease_minutes: int = 10) -> list[CaseNotification]:
    """Mark up to `limit` pending notifications as 'sending' and return them. A row stuck in 'sending' longer than
    the lease (n8n crashed mid-run) becomes claimable again, so nothing is lost."""
    now = as_utc(now or datetime.now(timezone.utc))
    stale = now - timedelta(minutes=lease_minutes)
    q = (
        select(CaseNotification)
        .where((CaseNotification.status == "pending") | ((CaseNotification.status == "sending") & (CaseNotification.claimed_at < stale)))
        .order_by(CaseNotification.id).limit(limit)
    )
    if session.get_bind().dialect.name == "postgresql":
        q = q.with_for_update(skip_locked=True)
    rows = session.execute(q).scalars().all()
    for row in rows:
        row.status, row.claimed_at, row.attempts = "sending", now, (row.attempts or 0) + 1
    session.flush()
    return rows


def mark_delivered(session: Session, row: CaseNotification, channel: str, now: datetime | None = None) -> CaseNotification:
    if row.status != "delivered":  # idempotent: a retried callback changes nothing
        row.status, row.delivered_at, row.delivery_channel = "delivered", as_utc(now or datetime.now(timezone.utc)), channel[:32]
    return row


def mark_failed(session: Session, row: CaseNotification, error: str, max_attempts: int = 5) -> CaseNotification:
    if row.status != "delivered":
        row.last_error = error[:300]
        row.status = "failed" if (row.attempts or 0) >= max_attempts else "pending"
    return row


TEMPLATE_PARAM_MAX = 900  # WhatsApp template parameter: one line, well under Meta's 1024-character body limit


def template_text(text: str) -> str:
    """The notification as the {{1}} value of the WhatsApp template rfd_case_update: one line (WhatsApp rejects
    line breaks, tabs and long runs of spaces in a parameter) and no final full stop (the template adds its own)."""
    one_line = re.sub(r"\s*\n+\s*", " · ", text or "").replace("\t", " ")
    one_line = re.sub(r" {2,}", " ", one_line).strip().rstrip(".।")
    return one_line if len(one_line) <= TEMPLATE_PARAM_MAX else one_line[: TEMPLATE_PARAM_MAX - 1].rstrip() + "…"


def _kipps_contact(row: CaseNotification) -> tuple[str | None, str | None]:
    """(channel, rfd_contact) of the notification's conversation; rfd_contact only for real WhatsApp rows."""
    session = object_session(row)
    conv = session.get(Conversation, row.conversation_id) if session is not None and row.conversation_id else None
    if conv is None:
        return None, None
    if conv.channel != "whatsapp" or row.simulated:
        return conv.channel, None
    return conv.channel, kipps_contact_code(get_settings(), conv.conversation_key)


def notification_out(row: CaseNotification) -> dict:
    channel, rfd_contact = _kipps_contact(row)
    return {
        "channel": channel, "rfd_contact": rfd_contact, "template_text": template_text(row.text),
        "id": row.id, "case_id": row.case_id, "case_ref": f"RFD-{row.case_id:06d}", "event": row.event, "text": row.text,
        "language": row.language, "simulated": row.simulated, "status": row.status, "attempts": row.attempts,
        "created_at": _iso(row.created_at), "delivered_at": _iso(row.delivered_at) if row.delivered_at else None,
        "delivery_channel": row.delivery_channel,
    }


# ---------------------------------------------------------------- test interface only


def preview(case: SupportCase) -> list[dict]:
    """All six notification texts for this case, rendered but NOT stored."""
    sample = {"human_response": {"message": "(example) We have contacted your bank's fraud team about your complaint."}}
    return [{"event": e, "text": render(case, e, **sample.get(e, {}))} for e in EVENTS]


def simulate(session: Session, case: SupportCase, event: str) -> CaseNotification | None:
    """A SIMULATED notification (test interface). It is labelled simulated, uses a unique key and never changes
    the case, its status or its follow-up state."""
    message = "(simulated) This is a test update from the support team." if event == "human_response" else ""
    text = "🧪 [SIMULATED] " + render(case, event, message=message)
    return queue(session, case, event, dedupe_key=f"sim:{case.id}:{event}:{uuid.uuid4().hex[:12]}", text=text, simulated=True)
