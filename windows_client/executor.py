"""
Maps a structured intent (from the brain's /intent endpoint) to a real
Windows action. This is the only file that touches the OS - keeping it
separate makes it easy to write an equivalent macOS/Linux executor later
without touching the brain at all.
"""
import difflib
import inspect
import os
import re
import subprocess
import traceback
import webbrowser

from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

import requests

BRAIN_URL = os.getenv("BRAIN_URL", "http://localhost:8008")
# Shared secret for the brain API. Required by the brain when ASSISTANT_TOKEN
# is set in .env; without it the brain only accepts requests from this PC.
_ASSISTANT_TOKEN = os.getenv("ASSISTANT_TOKEN", "")
BRAIN_HEADERS = {"X-Assistant-Token": _ASSISTANT_TOKEN} if _ASSISTANT_TOKEN else {}

_last_unread_emails = []

# Add to this as you go - common app name -> how to launch it on Windows.
APP_LAUNCHERS = {
    "chrome": "start chrome",
    "outlook": "start outlook",
    "spotify": "start spotify",
    "notepad": "notepad",
    "word": "start winword",
    "excel": "start excel",
    "calculator": "start calc",
    "code": "start code",
    "whatsapp": "start whatsapp:",
}

ALIASES = {
    "vs code": "code", "vscode": "code", "visual studio code": "code",
    "vso": "code", "s-code": "code", "s4": "excel", "gis code": "code",
    "google chrome": "chrome", "google": "chrome", "chrome browser": "chrome",
}

SITE_ALIASES = {
    "gmail": "https://mail.google.com", "google mail": "https://mail.google.com",
    "youtube": "https://www.youtube.com",
    "google maps": "https://maps.google.com", "maps": "https://maps.google.com",
    "google drive": "https://drive.google.com", "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com", "docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com", "sheets": "https://sheets.google.com",
    "whatsapp": "https://web.whatsapp.com", "whatsapp web": "https://web.whatsapp.com",
    "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "twitter": "https://www.x.com", "x": "https://www.x.com",
    "linkedin": "https://www.linkedin.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.com",
    "flipkart": "https://www.flipkart.com",
    "github": "https://www.github.com",
    "chatgpt": "https://chat.openai.com",
    "wikipedia": "https://www.wikipedia.org",
    "spotify": "https://open.spotify.com",
    "reddit": "https://www.reddit.com",
    "news": "https://news.google.com",
}

CONVERSATIONAL_SITES = {
    "gmail",
    "google mail",
    "whatsapp",
    "whatsapp web",
}

CONVERSATIONAL_APPS = {
    "whatsapp",
}


def open_app(app_name: str):
    key = app_name.lower().strip()
    
    if key in ALIASES:
        key = ALIASES[key]
        
    if key in APP_LAUNCHERS:
        cmd = APP_LAUNCHERS[key]
        subprocess.Popen(cmd, shell=True)
        if key in CONVERSATIONAL_APPS:
            return {
                "needs_followup": True,
                "message": f"Opening {app_name}. What would you like me to do?",
                "context": f"The user just opened {app_name} desktop app."
            }
        return f"Opening {app_name}."
        
    candidates = list(ALIASES.keys()) + list(APP_LAUNCHERS.keys())
    matches = difflib.get_close_matches(key, candidates, n=1, cutoff=0.6)
    
    if matches:
        matched_name = matches[0]
        if matched_name in ALIASES:
            matched_name = ALIASES[matched_name]
        return {
            "needs_confirmation": True,
            "kind": "app_suggestion",
            "suggested": matched_name,
            "original_action": "open_app",
            "original_params": {"app_name": matched_name}
        }
        
    # Fall back to websites if it wasn't found in apps
    if key in SITE_ALIASES:
        return open_website(key)
    site_matches = difflib.get_close_matches(key, SITE_ALIASES.keys(), n=1, cutoff=0.6)
    if site_matches:
        return open_website(site_matches[0])

    return f"I don't have '{app_name}' set up yet - add it to APP_LAUNCHERS or ALIASES in executor.py."


def web_search(query: str) -> str:
    webbrowser.open(f"https://www.google.com/search?q={requests.utils.quote(query)}")
    return f"Searching the web for {query}."


def open_website(site: str) -> str:
    key = site.lower().strip()
    url = SITE_ALIASES.get(key)
    if not url:
        import difflib
        close = difflib.get_close_matches(key, SITE_ALIASES.keys(), n=1, cutoff=0.6)
        if close:
            url = SITE_ALIASES[close[0]]
            site = close[0]
    if url:
        webbrowser.open(url)
        print(f"[debug] open_website resolved key: '{key}', in CONVERSATIONAL_SITES: {key in CONVERSATIONAL_SITES}")
        if key in CONVERSATIONAL_SITES:
            return {
                "needs_followup": True,
                "message": f"Opening {site}. What would you like me to do?",
                "context": f"The user just opened {site} website."
            }
        return f"Opening {site}."
    return web_search(site)  # fallback: just search for it


def draft_message(contact: str, intent: str) -> str:
    """Calls the brain's personalized drafting endpoint, then just
    surfaces the draft (v1: copies to clipboard) rather than actually
    sending it - sending should always stay a deliberate user action."""
    if len(intent.strip().split()) < 4:
        return {
            "needs_clarification": True,
            "message": f"What would you like to say to {contact}?",
            "action": "draft_message",
            "contact": contact
        }
    return _draft_message_core(contact, intent)

def _draft_message_core(contact: str, intent: str) -> str:
    resp = requests.post(
        f"{BRAIN_URL}/draft-message", json={"contact": contact, "intent": intent},
        headers=BRAIN_HEADERS, timeout=20
    )
    resp.raise_for_status()
    draft = resp.json()["draft"]

    try:
        import pyperclip

        pyperclip.copy(draft)
        return f"Drafted for {contact}, copied to clipboard: {draft}"
    except ImportError:
        return f"Drafted for {contact}: {draft}"


def set_reminder(when: str, label: str) -> str:
    # v1 stub - wire up to Windows Task Scheduler or a simple background
    # timer thread later. For now, just acknowledge it.
    return f"Reminder noted: {label} ({when}). (Reminder execution not wired up yet.)"


# Characters Windows forbids in names, plus control characters; and device names
# Windows reserves (a folder called "con" or "nul" can't be created or removed normally).
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                   *(f"lpt{i}" for i in range(1, 10))}
_MAX_NAME_LEN = 100


def safe_folder_name(name: str):
    """A plain folder name, or None. The name comes from the AI, so it must not be able
    to point anywhere else: no separators, '..', drive letters (':') or absolute paths."""
    n = (name or "").strip().rstrip(". ")         # Windows drops trailing dots/spaces anyway
    if not n or n in (".", "..") or len(n) > _MAX_NAME_LEN or _BAD_NAME_CHARS.search(n):
        return None
    if n.split(".")[0].strip().lower() in _RESERVED_NAMES:
        return None
    return n


def create_folder(name: str, location: str = "desktop", **_ignored) -> str:
    base_map = {
        "desktop": os.path.join(os.path.expanduser("~"), "Desktop"),
        "documents": os.path.join(os.path.expanduser("~"), "Documents"),
        "downloads": os.path.join(os.path.expanduser("~"), "Downloads"),
    }
    where = (location or "desktop").lower().strip()
    base = base_map.get(where, base_map["desktop"])
    where = where if where in base_map else "desktop"

    clean = safe_folder_name(name)
    if clean is None:
        return (f"I can't create a folder called '{name}'. Use a plain name without "
                "slashes, dots at the start, or symbols like : * ? < > |.")
    path = os.path.join(base, clean)
    # Belt and braces: the folder must end up directly inside the chosen base folder.
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(base):
        return f"I can't create a folder called '{name}'."
    try:
        os.makedirs(path, exist_ok=False)
        return f"Created folder '{clean}' in {where}."
    except FileExistsError:
        return f"A folder named '{clean}' already exists there."
    except OSError as e:
        return f"I couldn't create that folder ({e.strerror or 'error'})."


def _search_filesystem(query: str, only_dirs: bool = False, max_results: int = 5, max_depth: int = 4):
    import os as _os
    query_lower = query.lower()
    roots = [_os.path.expanduser("~"), "C:\\", "D:\\"]
    results = []
    seen_roots = set()
    for root in roots:
        if not _os.path.isdir(root) or root in seen_roots:
            continue
        seen_roots.add(root)
        base_depth = root.rstrip("\\/").count(_os.sep)
        for dirpath, dirnames, filenames in _os.walk(root):
            depth = dirpath.count(_os.sep) - base_depth
            if depth >= max_depth:
                dirnames[:] = []
                continue
            # skip noisy system dirs for speed
            dirnames[:] = [d for d in dirnames if d.lower() not in
                           ("windows", "$recycle.bin", "programdata", "node_modules", ".git")]
            for d in dirnames:
                if query_lower in d.lower():
                    results.append(_os.path.join(dirpath, d))
            if not only_dirs:
                for f in filenames:
                    if query_lower in f.lower():
                        results.append(_os.path.join(dirpath, f))
            if len(results) >= max_results:
                return results
    return results


def _find_folder_by_name(name: str):
    matches = _search_filesystem(name, only_dirs=True, max_results=1)
    return matches[0] if matches else None


def search_files(query: str) -> str:
    matches = _search_filesystem(query, max_results=5)
    if not matches:
        return f"Couldn't find anything matching '{query}'."
    print(f"[search_files] full matches for '{query}':")
    for m in matches:
        print(f"  {m}")
    if len(matches) == 1:
        import os as _os
        return f"Found it: {_os.path.basename(matches[0])}"
    import os as _os
    names = ", ".join(_os.path.basename(m) for m in matches[:3])
    extra = f" and {len(matches) - 3} more" if len(matches) > 3 else ""
    return f"Found {len(matches)} matches, including {names}{extra}. Full paths printed in the console."


def open_folder(name: str) -> str:
    common = {
        "desktop": os.path.join(os.path.expanduser("~"), "Desktop"),
        "documents": os.path.join(os.path.expanduser("~"), "Documents"),
        "downloads": os.path.join(os.path.expanduser("~"), "Downloads"),
        "pictures": os.path.join(os.path.expanduser("~"), "Pictures"),
    }
    key = name.lower().strip()
    if key in common:
        path = common[key]
    else:
        # fall back to searching for a folder with this name
        # across common drives (reuse search logic from search_files below)
        # Note: this is a synchronous full walk which can be slow on large drives -
        # a v2 could use Windows Search (via win32com) for instant results instead.
        path = _find_folder_by_name(key)
        if not path:
            return f"Couldn't find a folder named '{name}'."
    if os.path.isdir(path):
        os.startfile(path)
        return f"Opening {name} folder."
    return f"Couldn't find a folder named '{name}'."


def answer_question(question: str) -> str:
    resp = requests.post(f"{BRAIN_URL}/answer", json={"question": question}, headers=BRAIN_HEADERS, timeout=20)
    resp.raise_for_status()
    return resp.json()["answer"]


def play_video(query: str) -> str:
    key = os.getenv("YOUTUBE_API_KEY", "")
    if not key:
        webbrowser.open(f"https://www.youtube.com/results?search_query={requests.utils.quote(query)}")
        return f"No YouTube API key set - opened search results for {query} instead."
    resp = requests.get(
        "https://www.googleapis.com/youtube/v3/search",
        params={"part": "snippet", "q": query, "type": "video", "maxResults": 1, "key": key},
        timeout=15,
    )
    resp.raise_for_status()
    items = resp.json().get("items", [])
    if not items:
        return f"Couldn't find a video for {query}."
    video_id = items[0]["id"]["videoId"]
    webbrowser.open(f"https://www.youtube.com/watch?v={video_id}")
    return f"Playing {items[0]['snippet']['title']}."


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PREVIEW_WORDS = 40


def _spoken_preview(body: str) -> str:
    """The body as it should be read aloud before an irreversible send."""
    words = body.split()
    if len(words) <= _PREVIEW_WORDS:
        return body.strip()
    return " ".join(words[:_PREVIEW_WORDS]) + "... and more."

def looks_like_valid_email(addr: str) -> bool:
    return bool(EMAIL_RE.match(addr.strip()))


GMAIL_NOT_CONNECTED_SPEECH = "Gmail isn't connected. Sign in once on your PC with: python brain slash gmail client dot py."


def check_mail() -> dict | str:
    global _last_unread_emails
    try:
        resp = requests.get(f"{BRAIN_URL}/gmail/unread", headers=BRAIN_HEADERS, timeout=20)
        if resp.status_code == 503:
            return GMAIL_NOT_CONNECTED_SPEECH
        resp.raise_for_status()
        emails = resp.json().get("emails", [])
        _last_unread_emails = emails
        
        if not emails:
            return "No new emails."
        
        return {
            "needs_mail_walkthrough": True,
            "index": 0,
            "total": len(emails)
        }
    except Exception as e:
        return f"Failed to check mail: {e}"


_SUBJECT_WORDS = 6


def default_subject(body: str) -> str:
    """A short subject taken from the start of the body, used when none was spoken.
    It is shown in the draft panel, so the user can still change it."""
    words = re.sub(r"\s+", " ", body).strip().split(" ")
    subject = " ".join(words[:_SUBJECT_WORDS]).rstrip(".,!?;:")
    if len(words) > _SUBJECT_WORDS:
        subject += "..."
    return subject[:1].upper() + subject[1:] if subject else "(no subject)"


def resolve_recipient(to: str):
    """If `to` is a name ("Priya", "myself") rather than an address, look it up in the
    contacts built from sent mail. Returns (address_or_original, note_for_the_user)."""
    to = (to or "").strip()
    if looks_like_valid_email(to) or not to:
        return to, None
    try:
        resp = requests.post(f"{BRAIN_URL}/contacts/resolve", json={"name": to},
                             headers=BRAIN_HEADERS, timeout=30)
        if resp.status_code != 200:
            return to, None
        matches = resp.json().get("matches", [])
    except Exception:
        return to, None
    if not matches:
        return to, f"I couldn't find {to} in your contacts."
    first = matches[0]
    if first.get("self"):
        return first["email"], "to yourself"
    note = f"to {first['name']}"
    if len(matches) > 1:
        others = " and ".join(m["name"] for m in matches[1:])
        note += f" (I also found {others} - change it if needed)"
    return first["email"], note


def send_email_action(to: str, subject: str = "", body: str = "", **_ignored) -> dict:
    # **_ignored: the model sometimes adds extra fields (cc, tone...); don't crash on them.
    subject = (subject or "").strip() or default_subject(body or "")
    body = body or ""
    to, recipient_note = resolve_recipient(to)
    if not looks_like_valid_email(to):
        return {
            "needs_clarification": True,
            "action": "email_address_retry",
            "message": f"That address doesn't look right: {to}. Can you say the email address again, clearly?",
            "to": to,
            "recipient_note": recipient_note,
            "pending": {"subject": subject, "body": body}
        }
    return {
        "needs_confirmation": True,
        "kind": "send_email",
        "message": f"Ready to send to {to}, subject: {subject}. It says: {_spoken_preview(body)} Say yes to send or no to cancel.",
        "to": to,
        "recipient_note": recipient_note,
        "subject": subject,
        "body": body
    }


def _send_email_confirmed(to: str, subject: str, body: str) -> str:
    try:
        resp = requests.post(f"{BRAIN_URL}/gmail/send", json={"to": to, "subject": subject, "body": body},
                             headers=BRAIN_HEADERS, timeout=20)
        if resp.status_code == 503:
            return "Not sent. " + GMAIL_NOT_CONNECTED_SPEECH
        resp.raise_for_status()
        return f"Email sent to {to}."
    except Exception as e:
        return f"Failed to send email: {e}"


def revise_email(to: str, subject: str, body: str, instruction: str, walkthrough_index: int = None) -> dict:
    import json
    try:
        resp = requests.post(
            f"{BRAIN_URL}/revise-email",
            json={"to": to, "subject": subject, "body": body, "instruction": instruction},
            headers=BRAIN_HEADERS,
            timeout=20
        )
        resp.raise_for_status()
        
        data = resp.json()
        new_to = data.get("to", to)
        new_subject = data.get("subject", subject)
        new_body = data.get("body", body)
        recipient_note = None
        if new_to != to:
            new_to, recipient_note = resolve_recipient(new_to)   # "send it to Priya instead"

        if not looks_like_valid_email(new_to):
            return {
                "needs_clarification": True,
                "action": "email_address_retry",
                "message": f"That address doesn't look right: {new_to}. Can you say the email address again, clearly?",
                "to": new_to,
                "recipient_note": recipient_note,
                "pending": {"subject": new_subject, "body": new_body, "walkthrough_index": walkthrough_index}
            }

        result = {
            "needs_confirmation": True,
            "kind": "send_email",
            "message": f"Revised. Sending to {new_to}, subject: {new_subject}. Body: {new_body}. Say yes to send or no to cancel.",
            "to": new_to,
            "recipient_note": recipient_note,
            "subject": new_subject,
            "body": new_body
        }
        if walkthrough_index is not None:
            result["walkthrough_index"] = walkthrough_index
        return result
    except Exception as e:
        return f"Couldn't revise draft: {e}"

def _announce_email(index: int) -> dict:
    email = _last_unread_emails[index]
    sender_name = email["from"].split("<")[0].strip()
    position = f"({index+1} of {len(_last_unread_emails)}) " if len(_last_unread_emails) > 1 else ""
    msg = f"{position}From {sender_name}: {email['subject']}. {email['snippet'][:100]} Want to reply, or say next?"
    
    try:
        requests.post(f"{BRAIN_URL}/gmail/mark-read", json={"message_id": email["id"]},
                      headers=BRAIN_HEADERS, timeout=10)
    except Exception:
        pass
        
    return {
        "needs_confirmation": True,
        "kind": "mail_walkthrough",
        "message": msg,
        "index": index
    }

def _reply_to_current(index: int, instruction: str) -> dict:
    email = _last_unread_emails[index]
    sender_name = email["from"].split("<")[0].strip()
    
    addr_match = re.search(r"<(.+?)>", email["from"])
    to_addr = addr_match.group(1) if addr_match else email["from"]
    
    try:
        resp = requests.post(f"{BRAIN_URL}/generate-reply", json={
            "original_subject": email["subject"],
            "original_snippet": email["snippet"],
            "instruction": instruction or "write something appropriate"
        }, headers=BRAIN_HEADERS, timeout=20)
        resp.raise_for_status()
        body = resp.json()["body"]
    except Exception as e:
        return f"Failed to generate reply: {e}"
        
    subject = f"Re: {email['subject']}"
    if subject.lower().startswith("re: re:"):
        subject = subject[4:]
    
    return {
        "needs_confirmation": True,
        "kind": "send_email",
        "message": f"Replying to {sender_name}: {body}. Say yes to send or tell me what to change.",
        "to": to_addr,
        "subject": subject,
        "body": body,
        "walkthrough_index": index
    }

MAIL_WALKTHROUGH = {
    "announce": _announce_email,
    "reply": _reply_to_current
}


def _no_action(reason: str = "unclear", **_ignored) -> str:
    print(f"[no_action] {reason}")          # the AI's reason is for the console, not to be read out
    return "Sorry, I didn't catch that."


def _cannot_do(message: str = "", **_ignored) -> str:
    return message or "Sorry, I can't do that on this computer yet."


DISPATCH = {
    "open_app": open_app,
    "web_search": web_search,
    "draft_message": draft_message,
    "set_reminder": set_reminder,
    "create_folder": create_folder,
    "answer_question": answer_question,
    "play_video": play_video,
    "open_folder": open_folder,
    "search_files": search_files,
    "open_website": open_website,
    "check_mail": check_mail,
    "send_email": send_email_action,
    "no_action": _no_action,
    "cannot_do": _cannot_do,
}

# What to say when an action fails: "Sorry, I couldn't <label>."
_ACTION_LABELS = {
    "open_app": "open that app", "web_search": "search for that", "draft_message": "draft that message",
    "set_reminder": "set that reminder", "create_folder": "create that folder",
    "answer_question": "answer that", "play_video": "play that video", "open_folder": "open that folder",
    "search_files": "search your files", "open_website": "open that website",
    "check_mail": "check your mail", "send_email": "prepare that email",
}

def spoken_email(text: str) -> str:
    """Turn a spoken/transcribed address into text form:
    'J-O-H-N 42 at gmail dot com.' -> 'john42@gmail.com'.
    Returns "" if the text is a sentence rather than just an address
    ("send it to john at gmail dot com" must not become 'sendittojohn@gmail.com').
    Result may still be invalid - check with looks_like_valid_email()."""
    t = text.lower().strip().rstrip(".!?,")
    t = re.sub(r"\s+at\s+", "@", t)
    t = re.sub(r"\s+dot\s+", ".", t)
    t = re.sub(r"(?<=\w)-(?=\w)", "", t)       # spelled letters: j-o-h-n -> john
    local = t.split("@", 1)[0]
    if any(word in _SENTENCE_WORDS for word in re.findall(r"[a-z']+", local)):
        return ""
    return t.replace(" ", "")


# Words that show an utterance is an instruction, not a bare spoken address.
_SENTENCE_WORDS = {"send", "it", "to", "change", "recipient", "address", "email", "the", "is", "should",
                   "be", "make", "set", "use", "please", "instead", "mail", "reply", "and", "of", "for"}


def _retry_email_address(text: str, pending: dict) -> dict:
    cleaned = spoken_email(text)
    if not looks_like_valid_email(cleaned):
        return {
            "needs_clarification": True,
            "action": "email_address_retry",
            "message": f"That address doesn't look right: {cleaned}. Can you say the email address again, clearly?",
            "to": cleaned,
            "pending": pending
        }
    return {
        "needs_confirmation": True,
        "kind": "send_email",
        "message": f"Ready to send to {cleaned}, subject: {pending['subject']}. It says: {_spoken_preview(pending['body'])} Say yes to send or no to cancel.",
        "to": cleaned,
        "subject": pending['subject'],
        "body": pending['body']
    }

RESOLVE_CLARIFICATION = {
    "draft_message": lambda contact, text: _draft_message_core(contact, text),
    "email_address_retry": _retry_email_address
}


def execute(intent: dict):
    """Run one action from the brain. Never raises: every failure becomes a short
    sentence to speak (audit H4: failures used to be silent), and the AI's arguments
    are checked against the function first (audit H5: extra or missing ones crashed)."""
    action = intent.get("action")
    params = intent.get("params")
    params = params if isinstance(params, dict) else {}
    fn = DISPATCH.get(action)
    if not fn:
        print(f"[execute] unknown action {action!r}")
        return "Sorry, I can't do that yet."

    sig = inspect.signature(fn)
    takes_any = any(p.kind is p.VAR_KEYWORD for p in sig.parameters.values())
    args = {k: v for k, v in params.items() if takes_any or k in sig.parameters}
    if set(params) - set(args):
        print(f"[execute] {action}: ignoring unexpected details {sorted(set(params) - set(args))}")
    missing = [name for name, p in sig.parameters.items()
               if p.default is p.empty and p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
               and (args.get(name) is None or (isinstance(args.get(name), str) and not args[name].strip()))]
    if missing:
        print(f"[execute] {action}: missing {missing}")
        return "I didn't catch all the details for that. Please say it again with a bit more detail."

    try:
        return fn(**args)
    except Exception as e:
        print(f"[execute] {action} failed:")
        traceback.print_exc()
        label = _ACTION_LABELS.get(action, "do that")
        if isinstance(e, requests.RequestException):
            return f"Sorry, I couldn't {label}. A service didn't respond - please try again."
        return f"Sorry, I couldn't {label}."
