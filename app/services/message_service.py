"""IN SIMPLE WORDS:
The original simple reply logic ('hi' -> 'hello'), still used when Agent 1 is switched off.
FLOW: message -> contains 'hi'? -> 'hello' or default reply
WHAT'S INSIDE (technical, in easy words):
- generate_reply(message) -> str: Day-1 reply. Returns GREETING_REPLY if the text contains 'hi', else DEFAULT_REPLY.
  Used only when TRIAGE_ENABLED=false.

Message-processing logic, kept separate from HTTP routing."""

GREETING_REPLY = "hello"
DEFAULT_REPLY = "I received your message."


def generate_reply(message: str) -> str:
    """Return "hello" if the message contains "hi" (any case), else a default reply."""
    if "hi" in message.lower():
        return GREETING_REPLY
    return DEFAULT_REPLY
