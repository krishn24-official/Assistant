"""Everyday annoyances: noise/silence, small talk, "call ...", console noise."""
import logging

import numpy as np
import pytest

import quick_replies
import speech_gate
from conftest import say

R = 16000
rng = np.random.default_rng(0)


# ---- noise and silence never reach Whisper / the AI ----------------------------------

@pytest.mark.parametrize("name,audio", [
    ("silence", np.zeros(2 * R, np.int16)),
    ("white noise (rms 300)", (rng.standard_normal(2 * R) * 300).astype(np.int16)),
    ("loud white noise", (rng.standard_normal(2 * R) * 1500).astype(np.int16)),
    ("beep", (np.sin(2 * np.pi * 440 * np.arange(2 * R) / R) * 3000).astype(np.int16)),
])
def test_non_speech_is_rejected(name, audio):
    assert speech_gate.speech_seconds(audio) < speech_gate.MIN_SPEECH_S
    assert not speech_gate.contains_speech(audio)


def test_detector_failure_does_not_block_the_user(monkeypatch):
    import faster_whisper.vad as vad
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert speech_gate.contains_speech(np.ones(R, np.int16))


def test_listener_drops_noise_before_whisper(listener, brain, monkeypatch):
    import importlib
    real = importlib.reload(importlib.import_module("speech_gate"))
    # The listener fixture stubs has_speech to always pass; use the real check here.
    monkeypatch.setattr(listener, "has_speech", lambda a, t=50.0: listener._loud_enough(a, t) and real.contains_speech(a))
    called = []
    monkeypatch.setattr(listener, "transcribe", lambda a: called.append(1) or "You")
    noise = (rng.standard_normal(2 * R) * 300).astype(np.int16)
    listener._process_audio(noise, 0.0)
    assert not called and not brain.calls


def test_loud_enough_is_only_a_cheap_volume_check(listener):
    assert not listener._loud_enough(np.zeros(R, np.int16))
    assert listener._loud_enough((np.ones(R) * 300).astype(np.int16))


# ---- small talk and "call ..." answered instantly ------------------------------------

@pytest.mark.parametrize("said,reply", [
    ("Thank you.", "You're welcome!"), ("thanks a lot", "You're welcome!"), ("Okay, thanks!", "You're welcome!"),
    ("Hello", "Hi! What can I do for you?"), ("Good morning", "Good morning! What can I do for you?"),
    ("How are you?", "I'm doing well, thanks! What can I do for you?"), ("Bye.", "Goodbye!"),
])
def test_small_talk(listener, brain, said, reply):
    say(listener, said)
    assert listener.spoken[-1] == reply
    assert not brain.requests_to("/intent")                 # no AI call needed


@pytest.mark.parametrize("said", ["Call Rahul.", "please call mom", "can you phone Priya", "video call Ankit",
                                  "Dial 112", "ring dad"])
def test_call_requests(said):
    assert quick_replies.quick_reply(said) == quick_replies.CALL_REPLY


@pytest.mark.parametrize("said", ["call me later", "call it a day", "what do you call a baby cat",
                                  "play call of duty trailer", "thank you for the email, send it",
                                  "hello world in python", "open chrome", "say thanks to Priya"])
def test_normal_commands_are_not_intercepted(said):
    assert quick_replies.quick_reply(said) is None


def test_small_talk_while_a_draft_is_open_goes_to_the_draft(listener, brain):
    from test_draft_panel import FakePanel
    import executor
    listener._panel = FakePanel()
    listener._handle_result(executor.send_email_action("a@b.com", "s", "b"))
    say(listener, "thanks")                                 # the draft decides, not the quick reply
    assert brain.requests_to("/intent")


# ---- console: debug details hidden unless ASSISTANT_DEBUG=1 ---------------------------

def test_debug_lines_are_hidden_by_default(listener, brain, caplog, capsys):
    brain.intent = {"action": "no_action", "params": {"reason": "x"}}
    with caplog.at_level(logging.INFO, logger="assistant"):
        say(listener, "blah")
    shown = capsys.readouterr().out + "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.INFO)
    assert "_pending_confirmation" not in shown and "[debug]" not in shown
    assert "Heard: blah" in shown


def test_debug_lines_available_in_debug_mode(listener, brain, caplog):
    brain.intent = {"action": "no_action", "params": {"reason": "x"}}
    with caplog.at_level(logging.DEBUG, logger="assistant"):
        say(listener, "blah")
    assert any("_pending_confirmation" in r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG)


def test_no_print_inside_the_audio_callback(listener):
    import inspect
    src = inspect.getsource(listener._audio_callback)
    assert "print(" not in src
