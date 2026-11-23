"""Regression tests for the voice yes/no confirmation flow (audit C1, C3, H1, H7)."""
from unittest import mock

import pytest

import executor
from confirmation import classify_confirmation
from conftest import say


# ---- classifier -------------------------------------------------------------

@pytest.mark.parametrize("text", ["yes", "Yes.", "yeah", "yep", "okay", "sure",
                                  "yes please", "yes send it", "send it", "go ahead yes",
                                  "yes that's right", "Yes, send the email."])
def test_clear_yes(text):
    assert classify_confirmation(text) == "yes"


@pytest.mark.parametrize("text", ["no", "No.", "nope", "cancel", "never mind",
                                  "no thanks", "don't send it", "stop", "wait"])
def test_clear_no(text):
    assert classify_confirmation(text) == "no"


@pytest.mark.parametrize("text", ["yesterday", "my eyes hurt", "eyes", "I know",
                                  "notepad", "", "you", "yes and also add a line about friday"])
def test_not_a_yes_or_no(text):
    """Substrings must never count: 'yesterday' is not 'yes', 'know' is not 'no'."""
    assert classify_confirmation(text) is None


@pytest.mark.parametrize("text", ["yes wait no stop", "yes no", "okay don't send"])
def test_mixed_answers_are_ambiguous(text):
    assert classify_confirmation(text) == "ambiguous"


def test_long_sentence_with_no_is_an_instruction_not_a_refusal():
    assert classify_confirmation("no, change the subject to quarterly report please") is None


# ---- listener state machine ---------------------------------------------------

def _pending_send(listener):
    listener._handle_result(executor.send_email_action("boss@example.com", "resignation", "I quit"))


def _sent(post_mock):
    return [c for c in post_mock.call_args_list if c.args and "/gmail/send" in c.args[0]]


def test_no_clears_pending_email(listener):
    _pending_send(listener)
    say(listener, "no")
    assert listener._pending_confirmation is None


def test_declined_email_is_never_sent_by_a_later_yes(listener):
    """C1: before the fix, 'no' then 'yes' within 25 s sent the email."""
    _pending_send(listener)
    say(listener, "no")
    with mock.patch.object(executor.requests, "post") as post, \
         mock.patch.object(listener.requests, "post") as intent_post:
        intent_post.return_value.json.return_value = {"action": "no_action", "params": {"reason": "x"}}
        say(listener, "yes")
    assert not _sent(post)


def test_yes_sends_exactly_once(listener):
    _pending_send(listener)
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "yes send it")
    assert len(_sent(post)) == 1
    assert listener._pending_confirmation is None


@pytest.mark.parametrize("utterance", ["yesterday", "my eyes hurt"])
def test_words_containing_yes_do_not_send(listener, utterance):
    """C3: substring matching used to send on these."""
    _pending_send(listener)
    with mock.patch.object(executor.requests, "post") as post:
        post.return_value.json.return_value = {"to": "boss@example.com", "subject": "s", "body": "b"}
        say(listener, utterance)
    assert not _sent(post)


def test_mixed_answer_reasks_and_keeps_pending(listener):
    _pending_send(listener)
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "yes wait no stop")
    assert not _sent(post)
    assert listener._pending_confirmation is not None
    assert listener.spoken[-1] == "Sorry, was that a yes or a no?"


def test_no_to_app_suggestion_does_not_crash(listener):
    """H1: used to raise UnboundLocalError on `msg`."""
    listener._handle_result({"needs_confirmation": True, "kind": "app_suggestion", "suggested": "code",
                             "original_action": "open_app", "original_params": {"app_name": "code"}})
    say(listener, "no")
    assert listener._pending_confirmation is None
    assert listener.spoken[-1] == "Okay, I won't do that."
    assert listener.spoken.count("Okay, I won't do that.") == 1


def test_yes_to_app_suggestion_opens_app(listener):
    listener._handle_result({"needs_confirmation": True, "kind": "app_suggestion", "suggested": "code",
                             "original_action": "open_app", "original_params": {"app_name": "code"}})
    with mock.patch.object(executor.subprocess, "Popen") as popen:
        say(listener, "yes")
    popen.assert_called_once_with("start code", shell=True)


def test_answer_window_starts_after_the_question_is_spoken(listener):
    """Found in live testing: TTS took ~15 s of the 25 s window, so 'yes' arrived 'expired'."""
    clock = [1000.0]

    def slow_speak(msg):
        listener.spoken.append(msg)
        clock[0] += 15.0                      # the prompt takes 15 s to say

    with mock.patch.object(listener, "speak", slow_speak), \
         mock.patch.object(listener.time, "time", lambda: clock[0]):
        _pending_send(listener)
        clock[0] += 20.0                      # user answers 20 s after hearing it (35 s after creation)
        with mock.patch.object(executor.requests, "post") as post:
            say(listener, "yes")
    assert len(_sent(post)) == 1


def test_late_yes_is_told_it_timed_out_and_sends_nothing(listener):
    with mock.patch.object(listener.time, "time", lambda: 1000.0):
        _pending_send(listener)
    with mock.patch.object(listener.time, "time", lambda: 1000.0 + 60), \
         mock.patch.object(executor.requests, "post") as post, \
         mock.patch.object(listener.requests, "post") as brain:
        say(listener, "yes")
    assert not _sent(post)
    brain.assert_not_called()                 # not forwarded to the LLM as a command
    assert "timed out" in listener.spoken[-1]
    assert listener._pending_confirmation is None


@pytest.mark.parametrize("utterance", ["yesterday", "hmm okay then"])
def test_short_non_answer_reasks_instead_of_rewriting_email(listener, utterance):
    """Found in live testing: 'yesterday' became the new email body."""
    _pending_send(listener)
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, utterance)
    revise_calls = [c for c in post.call_args_list if c.args and "/revise-email" in c.args[0]]
    if len(utterance.split()) <= 2:
        assert not revise_calls
        assert listener.spoken[-1] == "Should I send it? Say yes or no, or tell me what to change."
        assert listener._pending_confirmation["body"] == "I quit"
    assert not _sent(post)


def test_real_edit_instruction_still_revises(listener):
    _pending_send(listener)
    with mock.patch.object(executor.requests, "post") as post:
        post.return_value.json.return_value = {"to": "boss@example.com", "subject": "resignation",
                                               "body": "I quit, effective Friday."}
        say(listener, "add effective friday to the body")
    assert any("/revise-email" in c.args[0] for c in post.call_args_list)
    assert listener._pending_confirmation["body"] == "I quit, effective Friday."
    assert not _sent(post)


def test_hotkey_auto_repeat_while_recording_is_silent(listener, capsys):
    """Holding the hotkey fires handle_command many times; repeats must not print or start work."""
    listener._is_recording = True
    try:
        for _ in range(50):
            listener.handle_command()
    finally:
        listener._is_recording = False
    assert capsys.readouterr().out == ""
    assert not listener._busy_lock.locked()


# ---- spoken confirmation content (H7) ---------------------------------------------

def test_confirmation_reads_the_body():
    msg = executor.send_email_action("a@b.com", "subject", "Please find the report attached.")["message"]
    assert "Please find the report attached." in msg


def test_long_body_is_truncated_for_speech():
    body = " ".join(f"word{i}" for i in range(100))
    msg = executor.send_email_action("a@b.com", "s", body)["message"]
    assert "word39" in msg and "word40" not in msg and "and more" in msg


def test_retried_address_confirmation_reads_the_body():
    r = executor._retry_email_address("john dot doe at gmail dot com", {"subject": "s", "body": "See you at noon"})
    assert r["to"] == "john.doe@gmail.com"
    assert "See you at noon" in r["message"]
