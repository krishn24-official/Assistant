import os
import base64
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

SIGN_IN_HINT = "Gmail is not connected. On the PC, run: python brain/gmail_client.py"


class GmailNotConnected(Exception):
    """No usable login. Raised instead of opening a browser from a server request."""


def _save(creds):
    with open(TOKEN_PATH, "w") as token:
        token.write(creds.to_json())


def get_gmail_service(interactive: bool = False):
    """Returns a Gmail API client.

    The browser sign-in only ever runs when interactive=True (the one-time
    command below). Server requests use interactive=False, so a missing or
    expired login raises GmailNotConnected instead of opening a browser
    window on every background mail poll."""
    creds = None
    if os.path.exists(TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)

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

def list_unread(max_results=15):
    service = get_gmail_service()
    results = service.users().messages().list(userId="me", labelIds=["INBOX", "UNREAD"], q="category:primary", maxResults=max_results).execute()
    messages = results.get("messages", [])
    
    emails = []
    for msg in messages:
        msg_data = service.users().messages().get(userId="me", id=msg["id"], format="metadata", metadataHeaders=["From", "Subject"]).execute()
        
        headers = msg_data.get("payload", {}).get("headers", [])
        from_hdr = next((h["value"] for h in headers if h["name"] == "From"), "Unknown")
        subject_hdr = next((h["value"] for h in headers if h["name"] == "Subject"), "No Subject")
        
        emails.append({
            "id": msg["id"],
            "from": from_hdr,
            "subject": subject_hdr,
            "snippet": msg_data.get("snippet", "")
        })
    return emails

def send_email(to: str, subject: str, body: str):
    service = get_gmail_service()
    
    message = MIMEText(body)
    message["to"] = to
    message["subject"] = subject
    
    encoded = base64.urlsafe_b64encode(message.as_bytes()).decode()
    create_message = {"raw": encoded}
    
    service.users().messages().send(userId="me", body=create_message).execute()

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
