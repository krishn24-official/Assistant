"""
Compare speech-recognition settings on the samples recorded with
tools/record_voice_samples.py. Uses only models already downloaded.

    python tools/eval_stt.py                 # default comparison
    python tools/eval_stt.py --details       # also show every transcript

Metrics per setting:
  keys     - share of important words recognised (names, apps, "yes"/"no"...).
             This is what decides whether a command works.
  address  - the spoken email address came out exactly right
  WER      - word error rate over whole sentences (lower is better)
  sec      - average transcription time per command on this PC
"""
import argparse
import io
import json
import os
import re
import sys
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "windows_client"))
SAMPLES = os.path.join(ROOT, "voice_samples")

from stt_config import SttSettings  # noqa: E402

NUMBERS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
           "seven": "7", "eight": "8", "nine": "9", "ten": "10", "versus": "vs"}

CONFIGS = [
    SttSettings("small.en", 5),                       # what runs today
    SttSettings("small.en", 5, hints=True),
    SttSettings("small.en", 1, vad=True),
    SttSettings("small.en", 1, hints=True, vad=True),
    SttSettings("base.en", 5, hints=True),
    SttSettings("medium", 5, hints=True),
]


def words(text):
    out = []
    for w in re.findall(r"[a-z0-9']+", text.lower().replace("-", " ")):
        out.append(NUMBERS.get(w, w))
    return out


def wer(ref, hyp):
    r, h = words(ref), words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def collapse_address(text):
    t = text.lower()
    t = re.sub(r"\s+at\s+", "@", t)
    t = re.sub(r"\s+dot\s+", ".", t)
    return re.sub(r"[\s\-,]", "", t)


def contact_names():
    path = os.path.join(ROOT, "brain", "contacts.json")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return [c["name"] for c in data.get("contacts", []) if c.get("name")][:40]


def load_wav(path):
    with open(path, "rb") as f:
        return io.BytesIO(f.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--details", action="store_true")
    ap.add_argument("--samples", default=SAMPLES, help="folder with manifest.json + wav files")
    args = ap.parse_args()
    samples = args.samples

    manifest = os.path.join(samples, "manifest.json")
    if not os.path.exists(manifest):
        sys.exit("No samples yet. Run: python tools/record_voice_samples.py")
    with open(manifest, encoding="utf-8") as f:
        items = [i for i in json.load(f) if os.path.exists(os.path.join(samples, i["file"]))]
    print(f"{len(items)} recorded samples\n")

    from faster_whisper import WhisperModel
    names = contact_names()
    results = []
    loaded = {}
    for cfg in CONFIGS:
        cfg.hint_words = names
        try:
            model = loaded.get(cfg.model) or WhisperModel(cfg.model, device="cpu", compute_type="int8",
                                                          local_files_only=True)
        except Exception as e:
            print(f"skip {cfg.label}: model not downloaded ({type(e).__name__})")
            continue
        loaded = {cfg.model: model}           # keep one model in memory at a time
        model.transcribe(load_wav(os.path.join(samples, items[0]["file"])), **cfg.transcribe_kwargs())  # warm-up

        key_hits = key_total = addr_ok = addr_total = 0
        wers, secs, rows = [], [], []
        for it in items:
            t0 = time.perf_counter()
            segs, _ = model.transcribe(load_wav(os.path.join(samples, it["file"])), **cfg.transcribe_kwargs())
            text = " ".join(s.text for s in segs).strip()
            secs.append(time.perf_counter() - t0)
            hyp = words(text)
            missed = [k for k in it["keys"] if k not in hyp]
            key_hits += len(it["keys"]) - len(missed)
            key_total += len(it["keys"])
            if it.get("address"):
                addr_total += 1
                addr_ok += collapse_address(it["address"]) in collapse_address(text)
            else:
                wers.append(wer(it["text"], text))
            rows.append((it["file"], text, missed))
        results.append((cfg, key_hits / key_total, addr_ok, addr_total, sum(wers) / max(1, len(wers)),
                        sum(secs) / len(secs), rows))
        print(f"done: {cfg.label}")

    print(f"\n{'setting':38} {'keys':>6} {'address':>8} {'WER':>6} {'sec':>6}")
    for cfg, keys, ok, tot, w, s, _ in results:
        addr = f"{ok}/{tot}" if tot else "-"
        print(f"{cfg.label:38} {keys:6.0%} {addr:>8} {w:6.0%} {s:6.2f}")

    for cfg, *_, rows in results:
        misses = [(f, t, m) for f, t, m in rows if m]
        if args.details or misses:
            print(f"\n{cfg.label}: " + ("all transcripts" if args.details else "commands with missed words"))
            for f, t, m in (rows if args.details else misses):
                print(f"  {f}  {t!r}" + (f"   missed: {', '.join(m)}" if m else ""))


if __name__ == "__main__":
    main()
