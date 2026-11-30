"""Speech output: one reusable voice instead of a new process per reply (audit H2:
~11 s before any sound, because every reply re-imported Whisper and onnxruntime)."""
import importlib
import sys
import threading
import time

import pytest


class FakeVoice:
    """Mimics SAPI.SpVoice: Speak(text, flags) is async; WaitUntilDone(ms) -> finished?"""
    def __init__(self, seconds_per_utterance=0.3):
        self.seconds = seconds_per_utterance
        self.spoken, self.purged = [], 0
        self._ends_at = 0.0
        self.overlaps = 0
        self.threads = set()

    def Speak(self, text, flags):
        self.threads.add(threading.current_thread().name)
        if flags & 2:                      # purge: stop now
            self.purged += 1
            self._ends_at = 0.0
            return
        if time.time() < self._ends_at:
            self.overlaps += 1
        self.spoken.append(text)
        self._ends_at = time.time() + self.seconds

    def WaitUntilDone(self, ms):
        if time.time() >= self._ends_at:
            return True
        time.sleep(ms / 1000)
        return time.time() >= self._ends_at


@pytest.fixture()
def tts():
    sys.modules.pop("tts", None)
    mod = importlib.import_module("tts")
    voice = FakeVoice()
    mod._voice_factory = lambda: voice
    mod.voice = voice
    yield mod
    mod.stop_speaking()


def test_speak_blocks_until_finished_and_reuses_one_voice(tts):
    t0 = time.time()
    tts.speak("Opening chrome.")
    tts.speak("Searching the web.")
    assert time.time() - t0 >= 0.55                       # waited for both
    assert tts.voice.spoken == ["Opening chrome.", "Searching the web."]
    assert tts.voice.threads == {"tts"}                   # same voice, same thread, no new processes


def test_no_process_is_started(tts, monkeypatch):
    import multiprocessing
    monkeypatch.setattr(multiprocessing.Process, "start", lambda self: pytest.fail("spawned a process"))
    tts.speak("hello")


def test_is_speaking_flag(tts):
    th = threading.Thread(target=tts.speak, args=("a longer sentence",))
    th.start()
    time.sleep(0.1)
    assert tts.is_speaking()
    th.join()
    assert not tts.is_speaking()


def test_stop_interrupts_quickly(tts):
    tts.voice.seconds = 5.0
    th = threading.Thread(target=tts.speak, args=("a very long reply",))
    th.start()
    time.sleep(0.2)
    t0 = time.time()
    tts.stop_speaking()
    th.join(2)
    assert not th.is_alive() and time.time() - t0 < 0.5
    assert tts.voice.purged == 1


def test_stop_also_cancels_queued_replies(tts):
    tts.voice.seconds = 5.0
    threads = [threading.Thread(target=tts.speak, args=(t,)) for t in ("first", "second", "third")]
    for th in threads:
        th.start()
        time.sleep(0.05)
    time.sleep(0.2)
    tts.stop_speaking()
    for th in threads:
        th.join(2)
        assert not th.is_alive()
    assert tts.voice.spoken == ["first"]                  # queued ones never started


def test_concurrent_callers_never_overlap(tts):
    tts.voice.seconds = 0.15
    threads = [threading.Thread(target=tts.speak, args=(f"msg {i}",)) for i in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(5)
    assert sorted(tts.voice.spoken) == [f"msg {i}" for i in range(5)]
    assert tts.voice.overlaps == 0


def test_speaking_works_again_after_stop(tts):
    tts.stop_speaking()
    tts.speak("after stop")
    assert tts.voice.spoken[-1] == "after stop"


def test_a_failing_utterance_does_not_kill_the_voice(tts):
    real_speak = tts.voice.Speak
    calls = []

    def flaky(text, flags):
        calls.append(text)
        if text == "boom":
            raise RuntimeError("SAPI error")
        return real_speak(text, flags)

    tts.voice.Speak = flaky
    tts.speak("boom")
    tts.speak("still alive")
    assert tts.voice.spoken[-1] == "still alive"


def test_empty_text_is_ignored(tts):
    tts.speak("   ")
    assert tts.voice.spoken == []
