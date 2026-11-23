"""
Classifies a spoken reply to a "say yes or no" prompt.

Matching is on whole words, never substrings, so "yesterday" or "my eyes"
can't confirm anything. Mixed answers ("yes wait no") are reported as
ambiguous so the caller can re-ask instead of guessing.
"""
import re
from typing import Optional

_YES = {"yes", "yeah", "yep", "yup", "sure", "correct", "confirm", "confirmed",
        "ok", "okay", "affirmative", "send"}
_NO = {"no", "nope", "nah", "cancel", "stop", "don't", "dont", "not", "never",
       "wait", "negative", "abort"}
_NEGATORS = {"don't", "dont", "not", "never", "no"}
# Words that may accompany a "yes" without changing its meaning.
_YES_FILLER = {"please", "it", "go", "ahead", "do", "that", "that's", "thats",
               "right", "absolutely", "definitely", "sounds", "good", "the",
               "email", "now", "true", "is"}

# Longer replies containing "no" are usually edit instructions
# ("no, change the subject to ..."), not a bare refusal.
_MAX_NO_WORDS = 5
_MAX_YES_WORDS = 6


def classify_confirmation(text: str) -> Optional[str]:
    """Return "yes", "no", "ambiguous", or None (not a yes/no answer)."""
    words = re.findall(r"[a-z']+", text.lower())
    if not words:
        return None

    # "don't send" / "not okay": a negator directly before a yes-word negates it.
    negated = {i + 1 for i, w in enumerate(words[:-1]) if w in _NEGATORS and words[i + 1] in _YES}
    has_yes = any(w in _YES for i, w in enumerate(words) if i not in negated)
    has_no = any(w in _NO for w in words)

    if has_yes and has_no:
        return "ambiguous"
    if has_no:
        return "no" if len(words) <= _MAX_NO_WORDS else None
    if has_yes and len(words) <= _MAX_YES_WORDS and all(w in _YES or w in _YES_FILLER for w in words):
        return "yes"
    return None
