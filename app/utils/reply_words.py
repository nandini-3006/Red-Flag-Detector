"""IN SIMPLE WORDS:
The words for "yes" and "no" in all six languages, in one place, so the conversation controller, Panic Mode and the
case follow-ups understand the same answers.
FLOW: short user answer -> YES_RE / NO_RE -> yes, no or neither
WHAT'S INSIDE (technical, in easy words):
- START / END: word edges that also work for Hindi, Marathi, Bengali and Tamil. Python's \\b does not: it sees a word
  edge at every vowel sign, so r"हाँ\\b" never matches "हाँ".
- YES_RE / NO_RE: match at the beginning of the answer ("ji nahi" / "जी नहीं" is a no, not a yes).
Used by services/conversation_controller.py, agents/incident_collector.py and services/case_notifications.py."""

from __future__ import annotations

import re

START = r"(?<![\w\u0900-\u0DFF])"
END = r"(?![\w\u0900-\u0DFF])"
_F = re.IGNORECASE | re.UNICODE

YES_RE = re.compile(
    r"^\W*(?:yes|y|yeah|yep|haan ji|haan|haa|han|ha|ji haan|ji(?!\s*(?:nahi|nahin|nhi|na)\b)|kar diya|de diya|"
    r"हाँ जी|हां जी|हाँ|हां|जी हाँ|जी हां|जी(?!\s*(?:नहीं|नही|ना))|कर दिया|दे दिया|"
    r"होय|हो(?!\s*(?:सक|गय|जा))|"
    r"ஆமாம்|ஆமா|ஆம்|"
    r"হ্যাঁ|হ্যা|হাঁ|জি|জ্বি)" + END,
    _F,
)
NO_RE = re.compile(
    r"^\W*(?:no|nope|n|ji nahi|ji nahin|bilkul nahi|nahi|nahin|nhi|na|never|"
    r"जी नहीं|जी नही|बिल्कुल नहीं|बिलकुल नहीं|नहीं|नही|ना|"
    r"नाही|अजिबात नाही|"
    r"இல்லவே இல்லை|இல்லை|இல்ல|"
    r"একদম না|নাহ|না)" + END,
    _F,
)
