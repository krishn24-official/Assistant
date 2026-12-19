"""Review follow-ups for email:
  1. errors are spoken as one short sentence, never raw exception text;
  2. an email is never sent twice, and a failed send keeps the draft for a safe retry;
  3. replies go to Reply-To and stay in the original Gmail conversation."""
import base64
import email
import threading
from unittest import mock

import pytest
import requests
from fastapi.testclient import TestClient

import executor
import gmail_client
import main
from config import settings
from conftest import say
from test_draft_panel import FakePanel


# ---- brain: the same send_id is sent at most once ----------------------------------------

@pytest.fixture()
def api():
    main._sends.clear()
    with mock.patch.object(settings, "api_token", ""):
        yield TestClient(main.app, client=("127.0.0.1", 50000), raise_server_exceptions=False)
    main._sends.clear()


MAIL = {"to": "boss@example.com", "subject": "Update", "body": "Done.", "send_id": "abc"}


def test_same_send_id_is_sent_once(api):
    with mock.patch.object(gmail_client, "send_email") as send:
        first = api.post("/gmail/send", json=MAIL)
        again = api.post("/gmail/send", json=MAIL)
    assert first.json() == {"ok": True}
    assert again.json() == {"ok": True, "already_sent": True}
    send.assert_called_once()


def test_failed_send_can_be_retried(api):
    with mock.patch.object(gmail_client, "send_email", side_effect=[RuntimeError("Gmail 500"), None]) as send:
        assert api.post("/gmail/send", json=MAIL).status_code == 500
        assert api.post("/gmail/send", json=MAIL).json() == {"ok": True}
    assert send.call_count == 2


def test_retry_while_first_attempt_is_still_sending_waits_for_it(api):
    """The client gave up waiting (timeout), the user said "send" again: one email only."""
    release, started, results = threading.Event(), threading.Event(), []

    def slow_send(*a, **k):
        started.set()
        release.wait(5)

    with mock.patch.object(gmail_client, "send_email", side_effect=slow_send) as send:
        first = threading.Thread(target=lambda: results.append(api.post("/gmail/send", json=MAIL).json()))
        first.start()
        assert started.wait(5)
        second = threading.Thread(target=lambda: results.append(api.post("/gmail/send", json=MAIL).json()))
        second.start()
        release.set()
        first.join(5)
        second.join(5)
    send.assert_called_once()
    assert sorted(r.get("already_sent", False) for r in results) == [False, True]


def test_without_send_id_every_request_sends(api):
    """Older clients don't send an id: nothing changes for them."""
    plain = {k: v for k, v in MAIL.items() if k != "send_id"}
    with mock.patch.object(gmail_client, "send_email") as send:
        api.post("/gmail/send", json=plain)
        api.post("/gmail/send", json=plain)
    assert send.call_count == 2


# ---- brain: reply headers --------------------------------------------------------------

def _sent_message(**kwargs):
    svc = mock.Mock()
    with mock.patch.object(gmail_client, "get_gmail_service", return_value=svc):
        gmail_client.send_email("boss@example.com", "Re: Lunch", "Sure.", **kwargs)
    body = svc.users.return_value.messages.return_value.send.call_args.kwargs["body"]
    return body, email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))


def test_reply_is_sent_in_the_original_thread():
    body, msg = _sent_message(thread_id="t42", in_reply_to="<m2@mail.com>", references="<m1@mail.com>")
    assert body["threadId"] == "t42"
    assert msg["In-Reply-To"] == "<m2@mail.com>"
    assert msg["References"] == "<m1@mail.com> <m2@mail.com>"


def test_new_email_has_no_thread_headers():
    body, msg = _sent_message()
    assert "threadId" not in body and msg["In-Reply-To"] is None and msg["References"] is None


def test_line_breaks_cannot_add_headers():
    svc = mock.Mock()
    with mock.patch.object(gmail_client, "get_gmail_service", return_value=svc):
        gmail_client.send_email("a@b.com", "Hi\r\nBcc: spy@evil.com", "x", in_reply_to="<m@x>\nBcc: spy@evil.com")
    raw = svc.users.return_value.messages.return_value.send.call_args.kwargs["body"]["raw"]
    msg = email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert msg["Bcc"] is None
    assert msg["Subject"] == "Hi Bcc: spy@evil.com"


def test_unread_mail_carries_what_a_reply_needs():
    data = {"threadId": "t42", "snippet": "hi", "payload": {"headers": [
        {"name": "From", "value": "List <list@x.com>"}, {"name": "Subject", "value": "News"},
        {"name": "Message-Id", "value": "<m2@x.com>"}, {"name": "References", "value": "<m1@x.com>"},
        {"name": "Reply-To", "value": "replies@x.com"}]}}
    s = gmail_client._summary("m2", data)
    assert (s["thread_id"], s["message_id"], s["references"], s["reply_to"]) == \
        ("t42", "<m2@x.com>", "<m1@x.com>", "replies@x.com")


# ---- client: reply address and thread ----------------------------------------------------

@pytest.mark.parametrize("mail, expected", [
    ({"from": "Priya <priya@x.com>"}, "priya@x.com"),
    ({"from": "priya@x.com"}, "priya@x.com"),
    ({"from": "List <list@x.com>", "reply_to": "Replies <replies@x.com>"}, "replies@x.com"),
    ({"from": "Priya <priya@x.com>", "reply_to": "not an address"}, "priya@x.com"),
])
def test_reply_address(mail, expected):
    assert executor.reply_address(mail) == expected


UNREAD = [{"id": "m2", "from": "List <list@x.com>", "reply_to": "replies@x.com", "subject": "Lunch?",
           "snippet": "Are you free", "thread_id": "t42", "message_id": "<m2@x.com>", "references": "<m1@x.com>"}]


def test_reply_draft_goes_to_reply_to_in_the_same_thread(listener, brain):
    brain.responses["/generate-reply"] = {"body": "Yes, see you then."}
    with mock.patch.object(executor, "_last_unread_emails", UNREAD):
        listener._handle_result(executor._reply_to_current(0, "say yes"))
        say(listener, "yes")
    sent = brain.sent[0]
    assert sent["to"] == "replies@x.com" and sent["subject"] == "Re: Lunch?"
    assert (sent["thread_id"], sent["in_reply_to"], sent["references"]) == ("t42", "<m2@x.com>", "<m1@x.com>")


def test_edited_reply_stays_in_the_thread(listener, brain):
    brain.responses["/generate-reply"] = {"body": "Yes."}
    brain.intent = {"action": "edit_draft", "params": {"body": "Yes, at 1 pm."}}
    with mock.patch.object(executor, "_last_unread_emails", UNREAD):
        listener._handle_result(executor._reply_to_current(0, "say yes"))
        say(listener, "make it say yes at 1 pm please")
        say(listener, "yes")
    assert brain.sent[0]["body"] == "Yes, at 1 pm." and brain.sent[0]["thread_id"] == "t42"


# ---- client: failed sends keep the draft; retries use the same send_id -------------------

def _send_calls(post):
    return [c.kwargs["json"] for c in post.call_args_list if c.args and c.args[0].endswith("/gmail/send")]


def _ok():
    r = mock.Mock(status_code=200)
    r.raise_for_status = lambda: None
    return r


def test_timeout_keeps_draft_and_retry_uses_the_same_send_id(listener):
    listener._handle_result(executor.send_email_action("boss@example.com", "Update", "Done."))
    with mock.patch.object(executor.requests, "post", side_effect=[requests.Timeout("read timed out"), _ok()]) as post:
        say(listener, "yes")
        assert listener._email_draft is not None                 # still open: nothing lost
        assert listener.spoken[-1] == executor.SEND_UNSURE
        say(listener, "send it")
    first, retry = _send_calls(post)
    assert first["send_id"] == retry["send_id"]                    # the brain won't send it twice
    assert listener._email_draft is None
    assert listener.spoken[-1] == "Email sent to boss@example.com."


def test_editing_after_a_failure_gives_a_new_send_id(listener, panel):
    listener._handle_result(executor.send_email_action("boss@example.com", "Update", "Done."))
    draft_id = panel.last["draft_id"]
    with mock.patch.object(executor.requests, "post", side_effect=[requests.ConnectionError("down"), _ok()]) as post:
        say(listener, "yes")
        panel.last["on_edit"]("body", "Done, all three items.")   # typed a change on the card
        listener._finish_email_draft(True, draft_id)
    first, second = _send_calls(post)
    assert first["send_id"] != second["send_id"] and second["body"] == "Done, all three items."


def test_failed_send_shows_the_problem_on_the_card(listener, panel):
    listener._handle_result(executor.send_email_action("boss@example.com", "Update", "Done."))
    with mock.patch.object(executor.requests, "post", side_effect=requests.ConnectionError("x")):
        say(listener, "yes")
    assert panel.last["notice"] == executor.SEND_FAILED
    assert not panel.closed                                        # card stays up, Send works again


def test_successful_send_still_moves_on_in_the_mail_walkthrough(listener, brain):
    brain.responses["/generate-reply"] = {"body": "Yes."}
    two = UNREAD + [{"id": "m3", "from": "Rahul <r@x.com>", "subject": "Notes", "snippet": "Here"}]
    with mock.patch.object(executor, "_last_unread_emails", two):
        listener._handle_result(executor._reply_to_current(0, "say yes"))
        say(listener, "yes")
    assert listener.spoken[-2] == "Email sent to replies@x.com."
    assert "Rahul" in listener.spoken[-1]                           # next email announced


@pytest.fixture()
def panel(listener):
    p = FakePanel()
    listener._panel = p
    return p


# ---- client: no raw error text read aloud ------------------------------------------------

RAW = "HTTPConnectionPool(host='localhost', port=8008): Max retries exceeded"


def test_check_mail_error_is_one_short_sentence():
    with mock.patch.object(executor.requests, "get", side_effect=requests.ConnectionError(RAW)):
        out = executor.check_mail()
    assert out == "Sorry, I couldn't check your mail. Please try again in a moment."


def test_reply_error_is_one_short_sentence():
    with mock.patch.object(executor, "_last_unread_emails", UNREAD), \
         mock.patch.object(executor.requests, "post", side_effect=requests.ConnectionError(RAW)):
        out = executor._reply_to_current(0, "say yes")
    assert out == "Sorry, I couldn't write a reply just now. Please try again."


@pytest.mark.parametrize("error, said", [
    (requests.ConnectionError(RAW), executor.SEND_FAILED),
    (requests.Timeout(RAW), executor.SEND_UNSURE),
])
def test_send_errors_are_one_short_sentence(error, said):
    with mock.patch.object(executor.requests, "post", side_effect=error):
        assert executor._send_email_confirmed("a@b.com", "s", "b") == (False, said)


def test_brain_error_status_is_not_read_out():
    r = mock.Mock(status_code=500)
    r.raise_for_status.side_effect = requests.HTTPError("500 Server Error: Internal Server Error for url: http://...")
    with mock.patch.object(executor.requests, "post", return_value=r):
        assert executor._send_email_confirmed("a@b.com", "s", "b") == (False, executor.SEND_FAILED)
