"""
Shared fixtures. Hardware-dependent modules (microphone, hotkeys, Whisper,
wake word, COM) are replaced with stubs, so these tests run anywhere and
never touch real devices or send real email.
"""
import importlib
import os
import sys
import types
from unittest import mock

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "brain"))
sys.path.insert(0, os.path.join(ROOT, "windows_client"))


class FakeBrain:
    """Stands in for the brain over HTTP (requests.post), routing by URL.
    `intent` is a dict, or a function of the /intent request body."""

    def __init__(self, intent=None, matches=None):
        self.intent = intent or {"action": "no_action", "params": {"reason": "x"}}
        self.matches = matches or []
        self.calls = []
        self.sent = []
        self.responses = {}        # path suffix -> JSON reply, for any other endpoint

    def post(self, url, json=None, **kwargs):
        self.calls.append((url, json))
        r = mock.Mock(status_code=200)
        r.raise_for_status = lambda: None
        if url.endswith("/intent"):
            r.json.return_value = self.intent(json) if callable(self.intent) else self.intent
        elif url.endswith("/gmail/send"):
            self.sent.append(json)
            r.json.return_value = {"ok": True}
        elif url.endswith("/contacts/resolve"):
            r.json.return_value = {"matches": self.matches}
        else:
            r.json.return_value = next((v for k, v in self.responses.items() if url.endswith(k)), {})
        return r

    def requests_to(self, path):
        return [body for url, body in self.calls if url.endswith(path)]


@pytest.fixture()
def brain():
    b = FakeBrain()
    with mock.patch("requests.post", b.post):
        yield b


@pytest.fixture(autouse=True)
def no_real_network():
    """No test may reach a real server (e.g. a brain running on this PC, or Gmail).
    Tests that need HTTP patch requests.post/get themselves, which bypasses this."""
    import requests

    def blocked(self, method, url, *args, **kwargs):
        raise requests.ConnectionError(f"network disabled in tests: {method} {url}")

    with mock.patch("requests.sessions.Session.request", blocked):
        yield


@pytest.fixture()
def listener():
    """Import hotkey_listener with every hardware module stubbed out."""
    fakes = {}
    for name in ["keyboard", "sounddevice", "faster_whisper", "openwakeword",
                 "openwakeword.model", "pythoncom"]:
        fakes[name] = types.ModuleType(name)
    fakes["faster_whisper"].WhisperModel = object
    fakes["openwakeword.model"].Model = object
    fakes["pythoncom"].CoInitialize = fakes["pythoncom"].CoUninitialize = lambda: None

    fake_tts = types.ModuleType("tts")
    fake_tts.spoken = []
    fake_tts.speak = fake_tts.spoken.append
    fake_tts.is_speaking = lambda: False
    fake_tts.stop_speaking = lambda: None
    fakes["tts"] = fake_tts

    with mock.patch.dict(sys.modules, fakes):
        sys.modules.pop("hotkey_listener", None)
        mod = importlib.import_module("hotkey_listener")
        mod.has_speech = lambda audio, threshold=50.0: True
        mod.spoken = fake_tts.spoken
        mod._panel_factory = lambda: None   # voice-only unless a test installs a panel
        mod._panel = None
        yield mod
        sys.modules.pop("hotkey_listener", None)


def say(listener, text):
    """Feed one recognised utterance through the listener's pipeline."""
    with mock.patch.object(listener, "transcribe", return_value=text):
        listener._process_audio(np.ones(10, dtype=np.int16), 0.0)
