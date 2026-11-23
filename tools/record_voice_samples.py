"""
Record your own voice reading ~20 typical commands, once, so speech recognition
settings can be compared on YOUR voice, accent and microphone.

    python tools/record_voice_samples.py            # record all
    python tools/record_voice_samples.py --only 5   # redo one sample

Stop hotkey_listener.py first (it would react to "Hey Jarvis").
Recordings are saved in voice_samples/ (gitignored) and never leave this PC.
Then run: python tools/eval_stt.py
"""
import argparse
import json
import os
import re
import sys
import threading
import wave

import numpy as np
import sounddevice as sd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "voice_samples")
CONTACTS = os.path.join(ROOT, "brain", "contacts.json")
RATE = 16000


def _contact_name(c):
    if c.get("name"):
        return c["name"].split()[0]
    first = re.split(r"[._\-+0-9]+", c["email"].split("@")[0])[0]
    return first.capitalize() if len(first) >= 3 else None


def build_prompts():
    me, contact = None, None
    if os.path.exists(CONTACTS):
        with open(CONTACTS, encoding="utf-8") as f:
            data = json.load(f)
        me = data.get("self")
        for c in data.get("contacts", []):
            if c["email"] != me and (name := _contact_name(c)):
                contact = name
                break

    # text = what to read; keys = words that must be recognised for the command to work
    prompts = [
        ("Open Chrome", ["chrome"]),
        ("Open Visual Studio Code", ["visual", "studio", "code"]),
        ("Search for the latest AI news", ["latest", "ai", "news"]),
        ("Play Arijit Singh songs on YouTube", ["arijit", "singh", "youtube"]),
        ("Play Naruto versus Luffy death battle on YouTube", ["naruto", "luffy"]),
        ("What is the capital of France", ["capital", "france"]),
        ("Open my downloads folder", ["downloads"]),
        ("Check my email", ["check", "email"]),
        ("Hey Jarvis, open YouTube", ["jarvis", "youtube"]),
        ("Send an email to myself saying the meeting is at five", ["myself", "meeting", "5"]),
        ("Email me saying hello from Jarvis", ["email", "me", "jarvis"]),
        ("Change the subject to Monday meeting", ["subject", "monday", "meeting"]),
        ("There is a spelling mistake in the body", ["spelling", "mistake", "body"]),
        ("Make it more formal", ["formal"]),
        ("Yes, send it", ["yes", "send"]),
        ("No", ["no"]),
        ("Cancel", ["cancel"]),
        ("Play the new Avengers trailer", ["avengers", "trailer"]),
    ]
    if contact:
        prompts.append((f"Send an email to {contact} saying I will call you tomorrow", [contact.lower(), "tomorrow"]))
    items = [{"text": t, "keys": k} for t, k in prompts]
    if me:
        items.append({"text": f"Send an email to {me} saying test   (spell or say the address the way you normally would)",
                      "keys": ["test"], "address": me})
    for i, item in enumerate(items, 1):
        item["file"] = f"{i:02d}.wav"
    return items


def record() -> np.ndarray:
    frames, stop = [], threading.Event()

    def cb(indata, n, t, status):
        frames.append(indata.copy())

    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", callback=cb):
        input("   Recording... press Enter when you finish speaking.")
    return np.concatenate(frames)[:, 0] if frames else np.zeros(0, np.int16)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=int, help="re-record just this sample number")
    args = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    items = build_prompts()
    with open(os.path.join(OUT, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, indent=1)

    try:
        print("Microphone:", sd.query_devices(kind="input")["name"])
    except Exception as e:
        sys.exit(f"No microphone available: {e}")
    print("Speak naturally, the way you talk to the assistant. Don't say 'Hey Jarvis' unless the line says it.\n")

    for n, item in enumerate(items, 1):
        if args.only and n != args.only:
            continue
        while True:
            print(f"[{n}/{len(items)}]  Say:  {item['text']}")
            input("   Press Enter to start.")
            audio = record()
            secs = len(audio) / RATE
            rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) if len(audio) else 0.0
            if secs < 0.5 or rms < 80:
                print(f"   That was very short or quiet ({secs:.1f}s, level {rms:.0f}). Let's redo it.")
                continue
            with wave.open(os.path.join(OUT, item["file"]), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(audio.tobytes())
            if input(f"   Saved ({secs:.1f}s). Enter = next, r = redo: ").strip().lower() != "r":
                break
        print()
    print(f"Done. {len(items)} samples in {OUT}\nNext: python tools/eval_stt.py")


if __name__ == "__main__":
    main()
