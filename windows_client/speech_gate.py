"""
Decide whether a recording contains speech before it goes to Whisper.

Without this, background noise or silence was transcribed by Whisper as "You"
and sent to the AI (a wasted call ending in "Sorry, I didn't catch that"; audit
M6). The old loudness check let noise through: white noise, rumble or a beep are
loud but not speech.

Uses the Silero voice-activity model bundled with faster-whisper (no download).
Measured: speech detected in every sample (shortest: a quick "yes", 0.35 s);
0.00 s found in silence, white noise, rumble, a beep tone and keyboard clicks;
about 10-20 ms per recording.
"""
import numpy as np

SAMPLE_RATE = 16000
MIN_SPEECH_S = 0.2           # below the shortest real word measured ("yes": 0.35 s)


def speech_seconds(audio: np.ndarray) -> float:
    """Seconds of speech found in 16 kHz int16 mono audio."""
    if audio is None or audio.size == 0:
        return 0.0
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    samples = audio.reshape(-1).astype(np.float32) / 32768.0
    opts = VadOptions(threshold=0.5, min_speech_duration_ms=150, min_silence_duration_ms=300, speech_pad_ms=0)
    return sum(t["end"] - t["start"] for t in get_speech_timestamps(samples, opts)) / SAMPLE_RATE


def contains_speech(audio: np.ndarray) -> bool:
    try:
        return speech_seconds(audio) >= MIN_SPEECH_S
    except Exception as e:
        # If the detector itself fails, don't block the user: let Whisper decide.
        print(f"[speech gate] voice detector unavailable ({e}); passing audio through")
        return True
