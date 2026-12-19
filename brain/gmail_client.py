import os
import base64
import logging
import threading
from email.mime.text import MIMEText
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
DIR_PATH = os.path.dirname(os.path.abspath(__file__))
TOKEN_PATH = os.path.join(DIR_PATH, "token.json")
CREDENTIALS_PATH = os.path.join(DIR_PATH, "credentials.json")

log = logging.getLogger("brain.gmail")

SIGN_IN_HINT ="Gmail is not connected. On the PC, run: python brain/gmail_client.py"


class GmailNotConnected(Exception):
    """No usable login. Raised instead of opening a browser from a server request."""


def _save(creds):
    # Write to a temp file and swap it in, so an interruption can't leave an empty token.json.
    tmp = TOKEN_PATH + ".tmp"
    with open(tmp, "w") as token:
        token.write(creds.to_json())
    os.replace(tmp, TOKEN_PATH)


def get_gmail_service(interactive: bool = False):
    """Returns a Gmail API client.

    The browser sign-in only ever runs when interactive=True (the one-time
    command below). Server requests use interactive=False, so a missing or
    expired login raises GmailNotConnected instead of opening a browser
    window on every background mail poll."""
    creds = None
    if os.path.exists(TOKEN_PATH):
        try:
            creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
        except (ValueError, KeyError):
            # Empty or corrupted token.json (JSONDecodeError is a ValueError): treat as signed out.
            creds = None
            if not interactive:
                raise GmailNotConnected(SIGN_IN_HINT + " (the saved login file is empty or damaged)")

    if creds and creds.valid:
        return build("gmail", "v1", credentials=creds)

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save(creds)
            return build("gmail", "v1", credentials=creds)
        except RefreshError:
            if not interactive:
                raise GmailNotConnected(SIGN_IN_HINT + " (the saved login has expired)")

    if not interactive:
        raise GmailNotConnected(SIGN_IN_HINT)

    flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, SCOPES)
    creds = flow.run_local_server(port=0)
    _save(creds)
    return build("gmail", "v1", credentials=creds)

# Sender, subject and preview of messages already fetched, by message id. They never
# change, so a repeat check (the client polls every minute) only needs the one list
# call; only new messages are fetched. Found in review (M8): every check used to make
# 1 + 15 calls, one after another.
_summary_cache = {}
_cache_lock = threading.Lock()


# Headers read for unread mail: enough to announce it, and to reply in the same thread.
_UNREAD_HEADERS = ["From", "Subject", "Message-ID", "References", "Reply-To"]


def _summary(msg_id: str, msg_data: dict) -> dict:
    headers = {h["name"].lower(): h["value"] for h in msg_data.get("payload", {}).get("headers", [])}
    return {
        "id": msg_id,
        "from": headers.get("from", "Unknown"),
        "subject": headers.get("subject", "No Subject"),
        "snippet": msg_data.get("snippet", ""),
        # For replies (found in review: replies started a new conversation, and went to
        # From even when the sender asked for answers at Reply-To, e.g. mailing lists).
        "thread_id": msg_data.get("threadId", ""),
        "message_id": headers.get("message-id", ""),
        "references": headers.get("references", ""),
        "reply_to": headers.get("reply-to", ""),
    }


def list_unread(max_results=15):
    """Unread mail in the primary inbox, newest first: one list call, plus one batch
    request for any messages not seen before."""
    service = get_gmail_service()
    results = service.users().messages().list(userId="me", labelIds=["INBOX", "UNREAD"], q="category:primary",
                                              maxResults=max_results).execute()
    ids = [m["id"] for m in results.get("messages", [])]

    with _cache_lock:
        known = {i: _summary_cache[i] for i in ids if i in _summary_cache}
    missing = [i for i in ids if i not in known]

    if missing:
        fetched = {}

        def collect(request_id, response, exception):
            if exception is not None:
                # Leave it out this time; it isn't cached, so the next check tries again.
                log.warning("Couldn't read unread message %s: %s", request_id, type(exception).__name__)
                return
            fetched[request_id] = _summary(request_id, response)

        batch = service.new_batch_http_request(callback=collect)
        for mid in missing:                  # at most max_results (15): well under the 100 limit
            batch.add(service.users().messages().get(
                userId="me", id=mid, format="metadata", metadataHeaders=_UNREAD_HEADERS), request_id=mid)
        batch.execute()
        known.update(fetched)

    with _cache_lock:
        _summary_cache.clear()               # keep only what is unread now: the cache stays small
        _summary_cache.update(known)
    return [known[i] for i in ids if i in known]

def _one_line(value: str) -> str:
    """Header values come from the AI or from other people's mail: a line break in one
    could add headers of its own (e.g. a hidden Bcc), so fold everything onto one line."""
    return " ".join((value or "").split())


def send_email(to: str, subject: str, body: str, thread_id: str = "", in_reply_to: str = "",
               references: str = ""):
    """Send a plain-text email. For a reply, pass the original's thread id, Message-ID and
    References, so Gmail (and the recipient's mail app) show it in the same conversation."""
    service = get_gmail_service()

    message = MIMEText(body)
    message["to"] = _one_line(to)
    message["subject"] = _one_line(subject)
    in_reply_to = _one_line(in_reply_to)
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = " ".join(x for x in (_one_line(references), in_reply_to) if x)

    create_message = {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}
    if thread_id:
        create_message["threadId"] = thread_id
    service.users().messages().send(userId="me", body=create_message).execute()

def get_profile_email() -> str:
    """The signed-in user's own address (no extra permission needed)."""
    return get_gmail_service().users().getProfile(userId="me").execute()["emailAddress"]


def list_sent_recipients(max_messages: int = 300) -> list:
    """People the user has emailed, from the To/Cc headers of sent mail.
    Reads headers only (format=metadata), never message bodies.
    Returns [{"name", "email", "count", "last"}], most-emailed first."""
    from email.utils import getaddresses

    service = get_gmail_service()
    ids, page = [], None
    while len(ids) < max_messages:
        res = service.users().messages().list(
            userId="me", q="in:sent", maxResults=min(100, max_messages - len(ids)), pageToken=page
        ).execute()
        ids += [m["id"] for m in res.get("messages", [])]
        page = res.get("nextPageToken")
        if not page:
            break

    people = {}

    def collect(_request_id, response, exception):
        if exception is not None:
            return
        headers = response.get("payload", {}).get("headers", [])
        values = [h["value"] for h in headers if h["name"].lower() in ("to", "cc")]
        when = int(response.get("internalDate", 0))
        for name, addr in getaddresses(values):
            addr = addr.strip().lower()
            if "@" not in addr:
                continue
            p = people.setdefault(addr, {"name": "", "email": addr, "count": 0, "last": 0})
            p["count"] += 1
            p["last"] = max(p["last"], when)
            name = name.strip().strip('"').strip()
            if name and not p["name"]:
                p["name"] = name

    for i in range(0, len(ids), 50):          # Gmail batch requests: keep well under the 100 limit
        batch = service.new_batch_http_request(callback=collect)
        for mid in ids[i:i + 50]:
            batch.add(service.users().messages().get(
                userId="me", id=mid, format="metadata", metadataHeaders=["To", "Cc"]))
        batch.execute()

    return sorted(people.values(), key=lambda p: (-p["count"], -p["last"]))


def mark_as_read(message_id: str):
    service = get_gmail_service()
    service.users().messages().modify(
        userId="me", id=message_id,
        body={"removeLabelIds": ["UNREAD"]}
    ).execute()


if __name__ == "__main__":
    # One-time sign-in: opens the browser, saves brain/token.json.
    get_gmail_service(interactive=True)
    print("Gmail connected. Saved login to", TOKEN_PATH)
