"""IN SIMPLE WORDS:
Removes secrets (OTPs, PINs, CVVs, passwords, full card numbers, Aadhaar numbers) from a message before
Agent 3 stores it or sends it to Gemini. Transaction references (UTR) and amounts are kept, because the
complaint draft needs them.
FLOW: text -> hide codes next to 'OTP/PIN/CVV/password' -> hide card numbers (keep last 4) -> hide Aadhaar -> safe text
WHAT'S INSIDE (technical, in easy words):
- redact_secrets(text) -> str: returns the text with secrets replaced by [otp-or-pin], [password], [card ending 1234],
  [aadhaar]. Used by services/conversation_store.py (stored messages), agents/incident_collector.py (answers)
  and agents/response_agent.py (history sent to Gemini).
- contains_secret(text) -> bool: True if redact_secrets would change anything (used to warn the user).

Unlike app.utils.input_normalizer.mask_sensitive (which masks every 4+ digit run for logs), this keeps UTRs and
amounts and removes only authentication secrets and identity numbers."""

from __future__ import annotations

import re

_F = re.IGNORECASE | re.UNICODE

# A 4-8 digit code next to a secret keyword, in either order ("OTP is 123456", "123456 is your OTP", "pin 1234").
_SECRET_WORDS = r"(?:otp|o\.t\.p|one[- ]time password|m-?pin|upi pin|atm pin|pin|cvv|cvc|passcode|security code|verification code|code|ओटीपी|पिन|ஓடிபி|யூபிஐ பின்|யுபிஐ பின்|ஏடிஎம் பின்|பின் நம்பர்|பின் எண்|ரகசிய எண்|ওটিপি|পিন|সিভিভি)"
# Small words between the keyword and the code ("OTP is 1234", "मेरा ओटीपी है 1234", "என் ஓடிபி 1234", "আমার ওটিপি হল 1234").
_LINK = r"(?:is|was|hai|tha|है|था|को|हा|आहे|होता|हल्ला|என்பது|இருந்தது|হল|হলো|হচ্ছে|ছিল|:|=|-)"
_OWNER = r"(?:is\s+(?:my|your|the)\s+|(?:मेरा|यह|ये|हा|माझा|என்|எனது|இது|আমার|এটা|এটি)\s+)"
_CODE_AFTER = re.compile(rf"({_SECRET_WORDS}\W{{0,3}}{_LINK}?\W{{0,3}})(\d(?:[\s-]?\d){{3,7}})(?!\d)", _F)
_CODE_BEFORE = re.compile(rf"(?<!\d)(\d(?:[\s-]?\d){{3,7}})(?!\d)(\W{{0,5}}{_OWNER}?{_SECRET_WORDS})", _F)
# "password is abc@123", "pwd: xyz", "पासवर्ड abc"
_PASSWORD = re.compile(rf"((?:password|passwd|pwd|पासवर्ड|பாஸ்வேர்ட்|கடவுச்சொல்|পাসওয়ার্ড)\W{{0,3}}{_LINK}?\W{{0,3}})(\S+)", _F)
# 13-19 digit card numbers (spaces/dashes allowed). Keep the last 4 digits for the complaint.
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
# Aadhaar: 12 digits written in 4-4-4 groups, or 12 digits right after the word Aadhaar.
_AADHAAR_GROUPED = re.compile(r"(?<!\d)\d{4}[ -]\d{4}[ -]\d{4}(?!\d)")
_AADHAAR_WORD = re.compile(r"((?:aadhaar|aadhar|adhar|आधार|ஆதார்|আধার)\D{0,15})(\d{12})(?!\d)", _F)


def _card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    if 13 <= len(digits) <= 19:
        return f"[card ending {digits[-4:]}]"
    return match.group()


def redact_secrets(text: str) -> str:
    if not text:
        return text
    text = _CODE_AFTER.sub(lambda m: m.group(1) + "[otp-or-pin]", text)
    text = _CODE_BEFORE.sub(lambda m: "[otp-or-pin]" + m.group(2), text)
    text = _PASSWORD.sub(lambda m: m.group(1) + "[password]", text)
    text = _CARD.sub(_card, text)  # before Aadhaar: a 16-digit card contains a 4-4-4 group
    text = _AADHAAR_WORD.sub(lambda m: m.group(1) + "[aadhaar]", text)
    text = _AADHAAR_GROUPED.sub("[aadhaar]", text)
    return text


def contains_secret(text: str) -> bool:
    return redact_secrets(text) != text
