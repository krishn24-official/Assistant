import stt_config
from stt_config import SttSettings


def test_defaults_match_previous_behaviour(monkeypatch):
    for k in ("STT_MODEL", "STT_BEAM", "STT_HINTS", "STT_VAD"):
        monkeypatch.delenv(k, raising=False)
    s = stt_config.from_env()
    assert (s.model, s.beam_size, s.hints, s.vad) == ("small.en", 5, False, False)
    assert s.transcribe_kwargs() == {"language": "en", "beam_size": 5}


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("STT_MODEL", "base.en")
    monkeypatch.setenv("STT_BEAM", "1")
    monkeypatch.setenv("STT_HINTS", "1")
    monkeypatch.setenv("STT_VAD", "1")
    s = stt_config.from_env()
    s.hint_words = ["Priya Sharma"]
    kw = s.transcribe_kwargs()
    assert kw["beam_size"] == 1 and kw["vad_filter"] is True
    assert kw["hotwords"].startswith("Jarvis, YouTube") and "Priya Sharma" in kw["hotwords"]


def test_hints_are_capped_and_deduplicated():
    text = stt_config.hint_text(["Jarvis", "youtube"] + [f"Person Number{i}" for i in range(100)])
    assert len(text) <= stt_config.MAX_HINT_CHARS
    assert text.lower().count("jarvis") == 1 and text.lower().count("youtube") == 1


def test_hints_off_sends_no_hotwords():
    s = SttSettings(hints=False, hint_words=["Priya"])
    assert "hotwords" not in s.transcribe_kwargs()
