"""A bad address keeps the draft on screen (found in live testing: the card closed
and the user was sent into a voice-only "say the address again" loop)."""
from unittest import mock

import pytest

import executor
from conftest import say
from test_draft_panel import FakePanel


@pytest.fixture()
def panel(listener):
    p = FakePanel()
    listener._panel = p
    return p


def _draft(listener, to="boss@example.com"):
    listener._handle_result(executor.send_email_action(to, "Hi", "Hello from Jarvis."))


@pytest.mark.parametrize("spoken,expected", [
    ("johndoe42 at gmail dot com", "johndoe42@gmail.com"),
    ("J-O-H-N-D-O-E 42 at gmail.com.", "johndoe42@gmail.com"),
    ("john dot doe at example dot com", "john.doe@example.com"),
])
def test_spoken_email(spoken, expected):
    assert executor.spoken_email(spoken) == expected


@pytest.mark.parametrize("sentence", ["send it to john at gmail dot com",
                                      "change recipient to krish at gmail dot com",
                                      "change the subject to lunch"])
def test_sentences_are_not_addresses(sentence):
    assert not executor.looks_like_valid_email(executor.spoken_email(sentence))


def test_bad_address_from_voice_edit_keeps_card_open(listener, panel, brain):
    _draft(listener)
    brain.intent = {"action": "edit_draft", "params": {"to": "Jon Doh 42 at theRID event or call"}}
    say(listener, "Change recipient to Jon Doh 42 at theRID event or call.")
    assert not panel.closed                                   # card was not closed
    assert panel.last["to"] == "Jon Doh 42 at theRID event or call"
    assert panel.last["changed"] == {"to"}
    assert panel.last["body"] == "Hello from Jarvis."          # rest of the draft kept
    # not an address and not a known contact:
    assert listener.spoken[-1] == ("I couldn't find Jon Doh 42 at theRID event or call in your "
                                   "contacts. Type the address on screen, or say it.")
    assert listener._email_draft is not None


def test_bad_address_on_first_draft_shows_card(listener, panel):
    _draft(listener, to="jonhdoe42 at theredgmail")
    assert panel.last["to"] == "jonhdoe42 at theredgmail"
    assert "Fix it on screen" in listener.spoken[-1]


def test_spoken_address_fixes_draft_without_llm(listener, panel):
    _draft(listener, to="bad address")
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "johndoe42 at gmail dot com")
        assert not any(u in c.args[0] for c in post.call_args_list for u in ("/revise-email", "/intent"))
    assert panel.last["to"] == "johndoe42@gmail.com"
    assert panel.last["changed"] == {"to"}
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "send it")
    (call,) = [c for c in post.call_args_list if "/gmail/send" in c.args[0]]
    sent = call.kwargs["json"]
    assert {k: sent[k] for k in ("to", "subject", "body")} == \
        {"to": "johndoe42@gmail.com", "subject": "Hi", "body": "Hello from Jarvis."}


def test_typed_fix_of_bad_address_then_send(listener, panel):
    _draft(listener, to="bad address")
    panel.last["on_edit"]("to", "johndoe42@gmail.com")
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "yes")
    assert [c for c in post.call_args_list if "/gmail/send" in c.args[0]]


def test_voice_only_mode_still_asks_by_voice(listener):
    listener._panel = False
    _draft(listener, to="bad address")
    assert listener._pending_clarification["action"] == "email_address_retry"
    assert "say the email address again" in listener.spoken[-1]
