"""
Instant answers for a few things that don't need the AI:

- small talk ("thank you", "hello", "bye") used to get "Sorry, I didn't catch that",
  because the AI classed it as "no command";
- "call <someone>": the PC can't make calls, but both cloud and local models sometimes
  turned it into a message draft instead of saying so.

Answering these here is also instant and works offline. Anything else goes to the brain.
"""
import re
from typing import Optional


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z']+", text.lower().replace("’", "'")))


_SMALL_TALK = {
    "You're welcome!": ["thank you", "thanks", "thank you so much", "thanks a lot", "thank you very much",
                        "thank you jarvis", "thanks jarvis", "cheers", "great thanks", "ok thanks",
                        "okay thanks", "okay thank you", "ok thank you", "perfect thanks", "nice thanks"],
    "Hi! What can I do for you?": ["hello", "hi", "hey", "hello there", "hi there", "hey there",
                                   "hello jarvis", "hi jarvis"],
    "Good morning! What can I do for you?": ["good morning", "morning"],
    "Good afternoon! What can I do for you?": ["good afternoon"],
    "Good evening! What can I do for you?": ["good evening"],
    "I'm doing well, thanks! What can I do for you?": ["how are you", "how are you doing", "how's it going",
                                                       "how are you today"],
    "Goodbye!": ["bye", "goodbye", "bye bye", "see you", "see you later"],
    "Good night!": ["good night", "goodnight"],
}
_LOOKUP = {phrase: reply for reply, phrases in _SMALL_TALK.items() for phrase in phrases}

# "call Rahul", "please call mom", "can you phone Priya", "video call Ankit" - but not
# "call me later", "call it a day", "what do you call ...", "call of duty".
_CALL = re.compile(
    r"^(?:(?:please|can you|could you|would you|jarvis)\s+)*(?:video\s+)?(?:call|phone|ring|dial)\s+"
    r"(?!(?:me|it|off|of|back|up)\b)\S", re.IGNORECASE)

CALL_REPLY = "Calling works from the phone app, not from this computer."


def quick_reply(text: str) -> Optional[str]:
    """A spoken reply for these cases, or None to let the brain handle the text."""
    reply = _LOOKUP.get(_norm(text))
    if reply:
        return reply
    if _CALL.match(text.strip()):
        return CALL_REPLY
    return None
