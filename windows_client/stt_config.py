"""
Speech-to-text settings, shared by the assistant and tools/eval_stt.py so that
what gets measured is exactly what runs.

Override in .env:
  STT_MODEL  = small.en | base.en | medium | ...   (faster-whisper model name)
  STT_BEAM   = 5          beam size (1 is faster, 5 is more accurate)
  STT_HINTS  = 1 | 0      prime Whisper with app names, "Jarvis" and contact names
  STT_VAD    = 1 | 0      skip silence before decoding
"""
import os
from dataclasses import dataclass, field
from typing import Iterable, List

# Words the assistant is expected to hear often and Whisper tends to get wrong.
BASE_HINTS = ["Jarvis", "YouTube", "Chrome", "Gmail", "WhatsApp", "Spotify",
              "Visual Studio Code", "Notepad", "Google"]
MAX_HINT_CHARS = 300          # keep the prompt short; long prompts make Whisper hallucinate


@dataclass
class SttSettings:
    model: str = "small.en"
    beam_size: int = 5
    hints: bool = False
    vad: bool = False
    hint_words: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        parts = [self.model, f"beam{self.beam_size}"]
        if self.hints:
            parts.append("hints")
        if self.vad:
            parts.append("vad")
        return " + ".join(parts)

    def transcribe_kwargs(self) -> dict:
        kw = {"language": "en", "beam_size": self.beam_size}
        if self.vad:
            kw["vad_filter"] = True
        if self.hints and self.hint_words:
            kw["hotwords"] = hint_text(self.hint_words)
        return kw


def hint_text(names: Iterable[str]) -> str:
    out, seen = [], set()
    for n in list(BASE_HINTS) + list(names):
        n = n.strip()
        if n and n.lower() not in seen:
            candidate = ", ".join(out + [n])
            if len(candidate) > MAX_HINT_CHARS:
                break
            out.append(n)
            seen.add(n.lower())
    return ", ".join(out)


def from_env() -> SttSettings:
    return SttSettings(
        model=os.getenv("STT_MODEL", "small.en"),
        beam_size=int(os.getenv("STT_BEAM", "5")),
        hints=os.getenv("STT_HINTS", "0") == "1",
        vad=os.getenv("STT_VAD", "0") == "1",
    )
