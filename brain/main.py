"""
Brain service. Both the Windows and (future) Android clients talk to this
over HTTP - it's the only place LLM calls happen.

Run: uvicorn main:app --reload --port 8008
"""
import hmac
import logging
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import contacts
import memory
import gmail_client
from config import settings
from llm_providers import ProviderError, generate_text, parse_intent

app = FastAPI(title="Voice Assistant Brain")
log = logging.getLogger("brain")

# Clients get a fixed message; the details (provider responses, which can contain
# account IDs, and exception text, which can contain file paths) stay in this console.
AI_UNAVAILABLE = "The AI service is unavailable right now. Please try again."
GMAIL_FAILED = "The Gmail request failed. The details are in the brain's console."


def _ai_unavailable(e: Exception) -> HTTPException:
    log.warning("All AI providers failed: %s", e)
    return HTTPException(status_code=502, detail=AI_UNAVAILABLE)


def _gmail_failed(e: Exception) -> HTTPException:
    log.error("Gmail request failed", exc_info=e)
    return HTTPException(status_code=500, detail=GMAIL_FAILED)


def _gmail_not_connected(e: Exception) -> HTTPException:
    # Our own sign-in instructions (gmail_client.SIGN_IN_HINT): safe to show.
    return HTTPException(status_code=503, detail=str(e))

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


@app.middleware("http")
async def require_auth(request: Request, call_next):
    """Every route (including /docs) can send mail or spend LLM quota, so:
    - token configured  -> require a matching X-Assistant-Token header
    - no token          -> accept requests from this machine only
    This holds no matter which --host uvicorn is started with."""
    token = settings.api_token
    if token:
        supplied = request.headers.get("x-assistant-token", "")
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            return JSONResponse({"detail": "Missing or wrong X-Assistant-Token."}, status_code=401)
    else:
        client_host = request.client.host if request.client else ""
        if client_host not in _LOOPBACK_HOSTS:
            return JSONResponse(
                {"detail": "Remote access is disabled. Set ASSISTANT_TOKEN in .env to allow it."},
                status_code=403,
            )
    return await call_next(request)


class IntentRequest(BaseModel):
    text: str
    context: Optional[str] = None


class ResolveContactRequest(BaseModel):
    name: str


@app.get("/contacts")
def get_contacts(refresh: bool = False):
    """Summary for the client: how many contacts and which names to prime speech recognition with.
    Addresses are not returned here; use /contacts/resolve for a specific name."""
    try:
        data = contacts.load(refresh=refresh)
    except gmail_client.GmailNotConnected as e:
        raise _gmail_not_connected(e)
    return {"count": len(data["contacts"]), "updated": data["updated"], "names": contacts.hint_names(data)}


@app.post("/contacts/resolve")
def resolve_contact(req: ResolveContactRequest):
    try:
        data = contacts.load()
    except gmail_client.GmailNotConnected as e:
        raise _gmail_not_connected(e)
    return {"matches": contacts.resolve(req.name, data)}


class RememberRequest(BaseModel):
    contact: str
    text: str


class DraftMessageRequest(BaseModel):
    contact: str
    intent: str


class AnswerRequest(BaseModel):
    question: str


class SendEmailRequest(BaseModel):
    to: str
    subject: str
    body: str

class GenerateReplyRequest(BaseModel):
    original_subject: str
    original_snippet: str
    instruction: str


class ReviseEmailRequest(BaseModel):
    to: str
    subject: str
    body: str
    instruction: str


class MarkReadRequest(BaseModel):
    message_id: str


@app.post("/intent")
def get_intent(req: IntentRequest):
    """Turn a transcribed command into a structured action. `context` describes what is
    on the user's screen (e.g. an open email draft) so edits to it can be recognised."""
    try:
        return parse_intent(req.text, extra_context=req.context)
    except ProviderError as e:
        raise _ai_unavailable(e)


@app.post("/remember")
def remember(req: RememberRequest):
    """Log a message the user actually sent - this is the training
    signal for style personalization. Call this from the client after
    the user approves/sends a drafted message (or edits then sends it -
    log the EDITED version, that's the real signal)."""
    memory.remember_message(req.contact, req.text)
    return {"ok": True}


@app.get("/style/{contact}")
def style_examples(contact: str, limit: int = 5):
    return {"contact": contact, "examples": memory.get_style_examples(contact, limit)}


@app.post("/draft-message")
def draft_message(req: DraftMessageRequest):
    """Draft a message in the user's own style, using their past
    messages to this contact (or globally, if none yet) as reference."""
    examples = memory.get_style_examples(req.contact)

    if examples:
        examples_block = "\n".join(f"- {e}" for e in examples)
        system_prompt = (
            "You draft short chat messages that sound exactly like the user "
            "normally writes. Match their tone, length, punctuation habits, "
            "and use of emoji/abbreviations. Reply with ONLY the message text, "
            "nothing else.\n\nExamples of how this user writes:\n" + examples_block
        )
    else:
        system_prompt = (
            "You draft short, natural chat messages. Reply with ONLY the "
            "message text, nothing else. (No style history yet for this user - "
            "use a friendly, casual default tone.)"
        )

    try:
        draft = generate_text(system_prompt, f"Write a message that: {req.intent}")
    except ProviderError as e:
        raise _ai_unavailable(e)

    return {"contact": req.contact, "draft": draft.strip(), "used_examples": len(examples)}


@app.post("/answer")
def answer_question(req: AnswerRequest):
    system_prompt = "You are a helpful voice assistant. Answer in AT MOST 2 short spoken sentences, under 40 words total. No markdown, no lists, no preamble like 'Sure!' - just the answer."
    try:
        answer = generate_text(system_prompt, req.question)
        return {"answer": answer}
    except ProviderError as e:
        raise _ai_unavailable(e)


@app.get("/health")
def health():
    return {"status": "ok", "provider_order": settings.provider_order}


@app.get("/gmail/unread")
def get_unread_emails():
    try:
        emails = gmail_client.list_unread()
        return {"emails": emails}
    except gmail_client.GmailNotConnected as e:
        raise _gmail_not_connected(e)
    except Exception as e:
        raise _gmail_failed(e)


@app.post("/gmail/send")
def send_email(req: SendEmailRequest):
    try:
        gmail_client.send_email(req.to, req.subject, req.body)
        return {"ok": True}
    except gmail_client.GmailNotConnected as e:
        raise _gmail_not_connected(e)
    except Exception as e:
        raise _gmail_failed(e)


@app.post("/gmail/mark-read")
def mark_read(req: MarkReadRequest):
    try:
        gmail_client.mark_as_read(req.message_id)
        return {"ok": True}
    except gmail_client.GmailNotConnected as e:
        raise _gmail_not_connected(e)
    except Exception as e:
        raise _gmail_failed(e)


@app.post("/generate-reply")
def generate_reply(req: GenerateReplyRequest):
    system_prompt = (
        "You are writing a short, natural email reply. Given the original email's subject "
        "and a snippet of its content, and the user's instruction for what to say, write "
        "ONLY the reply body - concise, 2-4 sentences unless the instruction implies more. "
        "If the instruction is something like 'write something for me' or empty, write a brief, "
        "polite, appropriate reply based on the snippet alone."
    )
    prompt = f"Subject: {req.original_subject}\nSnippet: {req.original_snippet}\nInstruction: {req.instruction}"
    try:
        from llm_providers import generate_text, ProviderError
        draft = generate_text(system_prompt, prompt).strip()
        return {"body": draft}
    except ProviderError as e:
        from fastapi import HTTPException
        raise _ai_unavailable(e)


@app.post("/revise-email")
def revise_email(req: ReviseEmailRequest):
    system_prompt = (
        "You are revising a draft email based on the user's instruction. Return ONLY "
        "the revised email in this exact format:\n"
        "TO: <email address>\n"
        "SUBJECT: <subject>\n"
        "BODY: <body>\n"
        "Keep it concise. If the instruction only concerns one field, keep the "
        "other fields UNCHANGED exactly as given - do not invent a new recipient, "
        "subject, or body unless the instruction asks for that specific field."
    )
    prompt = f"Original To: {req.to}\nOriginal Subject: {req.subject}\nOriginal Body: {req.body}\nInstruction: {req.instruction}"
    try:
        revised_text = generate_text(system_prompt, prompt).strip()
        import re
        match = re.search(
            r"TO:\s*(.*?)\nSUBJECT:\s*(.*?)\nBODY:\s*(.*)",
            revised_text,
            re.DOTALL
        )
        if match:
            to_address = match.group(1).strip() or req.to
            subject = match.group(2).strip() or req.subject
            body = match.group(3).strip() or req.body
        else:
            to_address, subject, body = req.to, req.subject, req.body
            
        return {"to": to_address, "subject": subject, "body": body}
    except ProviderError as e:
        raise _ai_unavailable(e)
