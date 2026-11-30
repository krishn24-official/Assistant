"""
Contact lookup so the user can say "email Priya" or "email myself" instead of
spelling an address (speech recognition gets spelled addresses wrong often).

The list is built from the To/Cc headers of the user's sent mail (headers only)
and cached locally in brain/contacts.json (gitignored). The file can be edited
by hand: add {"name": "...", "email": "..."} entries to "contacts".
"""
import difflib
import json
import os
import re
import time
from typing import Dict, List, Optional

import gmail_client

CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "contacts.json")
MAX_AGE_S = 24 * 3600

SELF_PHRASES = {"me", "myself", "my self", "self", "my email", "my own email", "my address",
                "my own address", "my mail", "my inbox", "to me", "to myself"}


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def load(refresh: bool = False) -> Dict:
    """{"self": address, "contacts": [...], "updated": epoch}. Rebuilt from Gmail
    when missing, older than a day, or refresh=True. Raises GmailNotConnected."""
    manual, cached = [], None
    if os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH, encoding="utf-8") as f:
                cached = json.load(f)
        except ValueError:
            cached = None                     # damaged file: rebuild it
        if cached and not refresh and time.time() - cached.get("updated", 0) < MAX_AGE_S:
            return cached
        # Entries the user added by hand ("manual": true) survive every rebuild.
        manual = [c for c in (cached or {}).get("contacts", []) if c.get("manual")]
    try:
        data = {
            "self": gmail_client.get_profile_email(),
            "contacts": manual + gmail_client.list_sent_recipients(),
            "updated": time.time(),
        }
    except Exception:
        if cached:
            return cached                     # Gmail unavailable: an old list beats no list
        raise
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    return data


def _words(contact: Dict) -> List[str]:
    """Words a person can be called by: display name + parts of the address before @."""
    local = contact["email"].split("@")[0]
    return _norm(contact.get("name", "")).split() + [w for w in re.split(r"[._\-+0-9]+", local.lower()) if w]


def _rank(query: str, contact: Dict) -> Optional[int]:
    """Lower is better; None = no match."""
    name = _norm(contact.get("name", ""))
    words = _words(contact)
    q_words = query.split()
    if query == name:
        return 0
    if all(w in words for w in q_words) or query == contact["email"].split("@")[0]:
        return 1                              # "priya" / "priya sharma" as whole words, or the address name
    if name.startswith(query):
        return 2
    if len(query) >= 3 and query in name.replace(" ", ""):
        return 3
    if max((difflib.SequenceMatcher(None, query, w).ratio() for w in words + [name]), default=0) >= 0.8:
        return 4                              # misheard: "pria" -> "priya"
    return None


def resolve(query: str, data: Dict, limit: int = 3) -> List[Dict]:
    """Best matches for a spoken name, most-emailed first among equally good matches."""
    q = _norm(query)
    if not q:
        return []
    if q in SELF_PHRASES:
        return [{"name": "you", "email": data["self"], "self": True}]
    ranked = [(r, c) for c in data.get("contacts", []) if (r := _rank(q, c)) is not None]
    if not ranked:
        return []
    best = min(r for r, _ in ranked)
    top = sorted((c for r, c in ranked if r == best), key=lambda c: -c.get("count", 0))
    return [{"name": c.get("name") or c["email"], "email": c["email"]} for c in top[:limit]]


def hint_names(data: Dict, limit: int = 40) -> List[str]:
    """Names to prime speech recognition with (most-emailed first)."""
    names = []
    for c in data.get("contacts", []):
        n = c.get("name", "").strip()
        if n and n not in names:
            names.append(n)
        if len(names) >= limit:
            break
    return names
