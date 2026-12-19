"""Typing mode: test the assistant without the push-to-talk key or a microphone."""
import importlib
import sys

import executor


def _feed(lines):
    it = iter(lines)
    return lambda prompt: next(it)


def test_typed_commands_go_through_the_same_path(listener, brain):
    brain.intent = {"action": "web_search", "params": {"query": "weather"}}
    with __import__("unittest").mock.patch.object(executor.webbrowser, "open") as web:
        listener.typing_loop(read=_feed(["search the weather", "", "quit"]))
    web.assert_called_once()
    assert brain.requests_to("/intent")[0]["text"] == "search the weather"
    assert listener.spoken[-1] == "Searching the web for weather."


def test_typing_mode_handles_the_email_card(listener, brain):
    from test_draft_panel import FakePanel
    listener._panel = FakePanel()
    brain.intent = {"action": "send_email", "params": {"to": "a@b.com", "body": "hi"}}
    listener.typing_loop(read=_feed(["email a@b.com saying hi", "send it", "quit"]))
    assert [{k: m[k] for k in ("to", "subject", "body")} for m in brain.sent] == \
        [{"to": "a@b.com", "subject": "Hi", "body": "hi"}]


def test_typing_mode_survives_errors_and_ctrl_c(listener, brain):
    def read(prompt, _calls=[]):
        _calls.append(1)
        if len(_calls) == 1:
            return "open chrome"
        raise KeyboardInterrupt
    brain.intent = {"action": "open_app", "params": {}}       # missing app_name -> TypeError inside
    listener.typing_loop(read=read)                           # must not raise


def test_hotkey_comes_from_env(monkeypatch, listener):
    monkeypatch.setenv("ASSISTANT_HOTKEY", "ctrl+shift+j")
    sys.modules.pop("hotkey_listener", None)
    # re-import inside the stubbed environment the listener fixture set up
    mod = importlib.import_module("hotkey_listener")
    assert mod.HOTKEY == "ctrl+shift+j"
