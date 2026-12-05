"""A question from the assistant must not swallow the user's next command.
Found in a status check: "call Rahul" became a message draft ("What would you like to
say to Rahul?"), and the next command "close chrome" was drafted as the message and
copied to the clipboard."""
from unittest import mock

import executor
from conftest import say


def _ask_about_rahul(listener):
    listener._handle_result(executor.draft_message("Rahul", "hi"))      # short -> asks what to say
    assert listener._pending_clarification["question"] == "What would you like to say to Rahul?"


def test_new_command_after_question_runs_and_drafts_nothing(listener, brain):
    _ask_about_rahul(listener)
    brain.intent = {"action": "cannot_do", "params": {"message": "I can't close apps yet."}}
    with mock.patch.object(executor, "_draft_message_core") as draft:
        say(listener, "close chrome")
    draft.assert_not_called()
    assert listener.spoken[-1] == "I can't close apps yet."
    assert listener._pending_clarification is None


def test_brain_sees_the_question(listener, brain):
    _ask_about_rahul(listener)
    say(listener, "close chrome")
    ctx = brain.requests_to("/intent")[0]["context"]
    assert "What would you like to say to Rahul?" in ctx and "contact: Rahul" in ctx


def test_real_answer_drafts_the_message(listener, brain):
    _ask_about_rahul(listener)
    brain.intent = {"action": "draft_message", "params": {"contact": "Rahul", "intent": "I'm running late"}}
    with mock.patch.object(executor, "_draft_message_core", return_value="Drafted for Rahul") as draft:
        say(listener, "tell him I'm running late")
    draft.assert_called_once_with("Rahul", "I'm running late")    # short answer is not re-asked
    assert listener.spoken[-1] == "Drafted for Rahul"


def test_answer_without_contact_keeps_the_asked_contact(listener, brain):
    _ask_about_rahul(listener)
    brain.intent = {"action": "draft_message", "params": {"intent": "see you at 5"}}
    with mock.patch.object(executor, "_draft_message_core", return_value="ok") as draft:
        say(listener, "see you at 5")
    draft.assert_called_once_with("Rahul", "see you at 5")


def test_cannot_do_is_spoken_plainly(listener, brain):
    brain.intent = {"action": "cannot_do", "params": {"message": "I can't control music yet."}}
    say(listener, "stop the music")
    assert listener.spoken[-1] == "I can't control music yet."
    assert listener._pending_clarification is None


def test_call_is_answered_without_asking_the_ai(listener, brain):
    """Both AIs sometimes turned "call Rahul" into a message draft; now it never reaches them."""
    say(listener, "call Rahul")
    assert listener.spoken[-1] == "Calling works from the phone app, not from this computer."
    assert not brain.requests_to("/intent")
    assert listener._pending_clarification is None


def test_cannot_do_without_message():
    assert executor.execute({"action": "cannot_do", "params": {}}) == "Sorry, I can't do that on this computer yet."
