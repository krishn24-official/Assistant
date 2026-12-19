"""
Push-to-talk loop:
  hold hotkey -> record mic -> transcribe (faster-whisper) ->
  POST to brain /intent -> execute locally -> speak confirmation.

Push-to-talk is far more reliable than always-on wake-word detection for
a v1 - add Porcupine wake-word support later once this works end to end.
"""
import hashlib
import io
import os
import wave
import time
import threading
import traceback
import uuid
import pythoncom
import collections

# Suppress HuggingFace cache symlink warnings on Windows
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

import keyboard  # global hotkey listener
import numpy as np
import requests
import sounddevice as sd
from faster_whisper import WhisperModel
import openwakeword
from openwakeword.model import Model

import itertools
import logging
import re

import executor
from executor import execute, RESOLVE_CLARIFICATION, BRAIN_HEADERS, looks_like_valid_email
from confirmation import classify_confirmation
import dialog_context
import file_search
import quick_replies
import speech_gate
import stt_config
from tts import speak
import tts

BRAIN_URL = os.getenv("BRAIN_URL", "http://localhost:8008")
HOTKEY = os.getenv("ASSISTANT_HOTKEY", "ctrl+alt+space")
SAMPLE_RATE = 16000

# Console output: "Heard", replies and [timing] lines by default; set ASSISTANT_DEBUG=1
# in .env to also see the internal [debug] details.
log = logging.getLogger("assistant")
_audio_status_count = [0]         # mic overflows etc., counted in the audio callback (no printing there)

stt_model = None
oww_model = None
_global_stream = None
STT = stt_config.from_env()


def _load_contact_names():
    """Contact names from the brain, to help Whisper spell them right. Best effort."""
    try:
        resp = requests.get(f"{BRAIN_URL}/contacts", headers=BRAIN_HEADERS, timeout=30)
        return resp.json().get("names", []) if resp.status_code == 200 else []
    except Exception:
        return []

def _init_models_and_stream():
    global stt_model, oww_model, _global_stream
    
    print(f"Loading speech-to-text model {STT.label} (first run downloads it, one-time)...")
    stt_model = WhisperModel(STT.model, device="cpu", compute_type="int8")
    speech_gate.speech_seconds(np.zeros(SAMPLE_RATE // 2, np.int16))   # load the voice detector now, not on the first command
    if STT.hints:
        STT.hint_words = _load_contact_names()
        print(f"[stt] hint words: {len(STT.hint_words)} contact names + app names")

    print("Checking/Downloading wake-word model...")
    openwakeword.utils.download_models()
    oww_model = Model(wakeword_models=["hey_jarvis"])
    
    _global_stream = sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=CHUNK_SIZE,
        callback=_audio_callback
    )
    _global_stream.start()

_busy_lock = threading.Lock()
_buffer_lock = threading.Lock()
_is_recording = False
_last_print_time = 0
_pending_confirmation = None      # short yes/no questions (app suggestion, mail walkthrough)
_email_draft = None               # the email waiting for Send / Cancel (its own slot, so other
                                  # questions or commands never replace an open draft)
_pending_clarification = None
_last_wake_word_time = 0
# Replies to "send this email?" shorter than this (and not yes/no) are re-asked, not treated as edits.
_MIN_EDIT_WORDS = 2
# Seconds to answer "send this email?", counted from when the question has been spoken.
# Typing in the draft panel restarts it.
SEND_EMAIL_TIMEOUT = 30.0

# Draft panel (confirm_panel.py). Set ASSISTANT_PANEL=0 in .env to use voice only.
PANEL_ENABLED = os.getenv("ASSISTANT_PANEL", "1") != "0"
_panel = None                 # ConfirmPanel, or False if it could not start
_panel_factory = None         # tests inject a fake here
_draft_ids = itertools.count(1)
# Guards _pending_confirmation against the panel thread (edits, timeout) and
# the Send button racing a spoken "yes": a draft can only be taken once.
_pending_lock = threading.RLock()

CHUNK_SIZE = 1280
MAX_CHUNKS = int(SAMPLE_RATE * 1.5 / CHUNK_SIZE)
_audio_buffer = collections.deque(maxlen=MAX_CHUNKS)
_record_frames = []

def _audio_callback(indata, frames, time_info, status):
    global _last_wake_word_time
    if status:
        _audio_status_count[0] += 1          # e.g. input overflow; never print inside the callback
        
    if oww_model is not None and not _is_recording and not _busy_lock.locked():
        if tts.is_speaking():
            pass  # Suppress inference so self-audio isn't picked up
        else:
            prediction = oww_model.predict(indata[:, 0])
            score = prediction.get("hey_jarvis", 0.0)
            
            if score > 0.5:
                now = time.time()
                if now - _last_wake_word_time > 2.0:
                    _last_wake_word_time = now
                    if _busy_lock.acquire(blocking=False):
                        # Printing happens in the handler thread: anything slow in this audio
                        # callback makes the microphone drop samples ("input overflow").
                        threading.Thread(target=_handle_wake_word_command, args=(float(score),),
                                         daemon=True).start()

    with _buffer_lock:
        if _is_recording:
            _record_frames.append(indata.copy())
        else:
            _audio_buffer.append(indata.copy())



def record_while_held(hotkey: str) -> np.ndarray:
    global _is_recording, _record_frames
    
    with _buffer_lock:
        log.debug(f"pre-buffer len: {len(_audio_buffer)}, record_frames len: {len(_record_frames)}")
        _record_frames = list(_audio_buffer)
        _is_recording = True
        
    print(f"[{hotkey}] held - recording... release to stop.")
    
    try:
        while keyboard.is_pressed(hotkey.split("+")[-1]):
            time.sleep(0.05)
    finally:
        with _buffer_lock:
            _is_recording = False
            captured = _record_frames
            _record_frames = []
            _audio_buffer.clear()
            
    if not captured:
        return np.array([], dtype=np.int16)
    return np.concatenate(captured, axis=0)


def _record_until_silence(max_duration=12.0, silence_duration=1.5, threshold=50.0, include_prebuffer=False) -> np.ndarray:
    global _is_recording, _record_frames
    
    with _buffer_lock:
        if include_prebuffer:
            _record_frames = list(_audio_buffer)
        else:
            _record_frames = []
        _is_recording = True
        
    print(f"[wake word] recording... (stop on silence)")
    
    t_start = time.time()
    last_speech_time = t_start
    
    try:
        while True:
            time.sleep(0.1)
            now = time.time()
            if now - t_start > max_duration:
                print("[wake word] max duration reached")
                break
                
            with _buffer_lock:
                recent_frames_count = int(SAMPLE_RATE * 0.5 / CHUNK_SIZE)
                recent_frames = _record_frames[-recent_frames_count:]
                
            if recent_frames:
                recent_audio = np.concatenate(recent_frames, axis=0)
                if _loud_enough(recent_audio, threshold):    # cheap check, runs every 100 ms
                    last_speech_time = now
            
            if now - last_speech_time > silence_duration:
                print("[wake word] silence detected")
                break
    finally:
        with _buffer_lock:
            _is_recording = False
            captured = _record_frames
            _record_frames = []
            _audio_buffer.clear()
            
    if not captured:
        return np.array([], dtype=np.int16)
    return np.concatenate(captured, axis=0)

def _loud_enough(audio, threshold=50.0) -> bool:
    if audio.size == 0:
        return False
    return float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) > threshold


def _report_audio_status():
    """Mic warnings (e.g. input overflow) counted during the recording, reported once, in debug mode."""
    if _audio_status_count[0]:
        log.debug(f"microphone reported {_audio_status_count[0]} buffer warning(s) during this recording")
        _audio_status_count[0] = 0


def has_speech(audio, threshold=50.0) -> bool:
    """Final check before Whisper: loud enough AND the voice detector hears speech.
    Noise and silence used to be transcribed as "You" and sent to the AI."""
    if not _loud_enough(audio, threshold):
        return False
    speech = speech_gate.contains_speech(audio)
    log.debug(f"voice detector: speech={speech}")
    return speech


def transcribe(audio: np.ndarray) -> str:
    if audio.size == 0:
        return ""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(audio.tobytes())
    buf.seek(0)

    segments, _ = stt_model.transcribe(buf, **STT.transcribe_kwargs())
    return " ".join(seg.text for seg in segments).strip()


def _say(msg: str) -> None:
    print(msg)
    t0_speak = time.time()
    speak(msg)
    log.info(f"[timing] speak: {time.time() - t0_speak:.2f}s")


def _announce_next_email(index: int) -> None:
    next_index = index + 1
    if next_index < len(executor._last_unread_emails):
        _handle_result(executor.MAIL_WALKTHROUGH["announce"](next_index))
    else:
        _say("That's all your unread emails.")


# ---- email draft panel ---------------------------------------------------------

def _get_panel():
    """The draft panel, created on first use; None if disabled or no display."""
    global _panel
    if not PANEL_ENABLED:
        return None
    if _panel is None:
        try:
            if _panel_factory is not None:
                _panel = _panel_factory() or False
            else:
                from confirm_panel import ConfirmPanel
                _panel = ConfirmPanel()
        except Exception as e:
            print(f"[panel] unavailable, using voice only: {e}")
            _panel = False
    return _panel if (_panel and _panel.available) else None


def _close_panel(status: str, ok: bool = True, delay_ms: int = 2000) -> None:
    panel = _get_panel()
    if panel:
        panel.close(status, ok=ok, delay_ms=delay_ms)


def _panel_edit(draft_id, field, value):
    """Typing in the panel: write the field into the draft."""
    with _pending_lock:
        p = _email_draft
        if p and p.get("draft_id") == draft_id:
            if field in ("to", "subject", "body"):
                p[field] = value
            p["timestamp"] = time.time()



def _panel_decision(draft_id, send: bool):
    """Send / Cancel button (runs on its own thread)."""
    tts.stop_speaking()                     # don't make the user wait for the prompt to finish
    with _busy_lock:
        _finish_email_draft(send, draft_id)


def _show_email_panel(result, notice: str = None) -> bool:
    panel = _get_panel()
    if not panel:
        return False
    did = result["draft_id"]

    def spawn(send):
        threading.Thread(target=_panel_decision, args=(did, send), daemon=True).start()

    return panel.show_email(
        did, result["to"], result["subject"], result["body"],
        changed=result.get("changed", ()),
        on_edit=lambda field, value: _panel_edit(did, field, value),
        on_send=lambda: spawn(True),
        on_cancel=lambda: spawn(False),
        # No countdown: a draft on screen stays until Send / Cancel.
        remaining=lambda: None,
        on_timeout=lambda: None,
        total_seconds=SEND_EMAIL_TIMEOUT,
        notice=notice,
    )


def _email_prompt(result) -> str:
    """Short spoken prompt used when the draft is visible on screen."""
    note = result.get("recipient_note")
    if not looks_like_valid_email(result.get("to", "")):
        if note:                                  # e.g. "I couldn't find Vikram in your contacts."
            return f"{note} Type the address on screen, or say it."
        return "That address doesn't look right. Fix it on screen, or say the correct address."
    if result.get("revised"):
        return f"Updated{', now ' + note if note else ''}. Say send, or tell me what to change."
    if result.get("walkthrough_index") is not None:
        return "Here's your reply. Say send, or tell me what to change."
    if note:
        return f"Here's your draft {note}. Say send, or tell me what to change."
    return "Here's your draft. Say send, or tell me what to change."


def _finish_email_draft(send: bool, draft_id=None) -> bool:
    """The single place a pending email is sent or dropped, for voice and buttons.
    Returns False if there was no matching draft (already handled or timed out)."""
    global _email_draft
    with _pending_lock:
        p = _email_draft
        if not p or (draft_id is not None and p.get("draft_id") != draft_id):
            return False
        bad_address = send and not looks_like_valid_email(p["to"])
        if bad_address:
            p["timestamp"] = time.time()    # keep the draft so it can be fixed
        elif not send:
            _email_draft = None
        # Sending: the draft stays until Gmail confirms, so a failed send can be retried.

    if bad_address:
        _say("The address in the draft doesn't look right. Fix it on screen, or tell me the correct address.")
        return True

    if not send:
        _close_panel("Cancelled - nothing was sent.")
        _say("Okay, I won't send it.")
    else:
        ok, result = executor._send_email_confirmed(p["to"], p["subject"], p["body"],
                                                    send_id=_send_id(p), reply=p.get("reply"))
        if not ok:
            # Keep the draft (found in review: it was dropped, so a retry meant dictating it
            # again). Saying "send" again is safe: the same email has the same send_id.
            p["timestamp"] = time.time()
            if p.get("on_panel"):
                _show_email_panel(p, notice=result)
            _say(result)
            return True
        with _pending_lock:
            if _email_draft is p:
                _email_draft = None
        _close_panel("Sent ✓")
        _say(result)
    if p.get("walkthrough_index") is not None:
        _announce_next_email(p["walkthrough_index"])
    return True


def _send_id(draft) -> str:
    """Same draft + same text = same id, so the brain sends it at most once. An edit
    changes the id: the user wants the new text sent, not the old one confirmed."""
    key = "\n".join([draft["nonce"], draft["to"], draft["subject"], draft["body"]])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _address_retry_as_draft(result):
    """With the panel available, a bad address keeps the draft on screen (address in red,
    Send disabled) instead of switching to a voice-only "say it again" loop."""
    pending = result.get("pending") or {}
    draft = {
        "needs_confirmation": True, "kind": "send_email",
        "to": result.get("to", ""), "subject": pending.get("subject", ""), "body": pending.get("body", ""),
        "message": result["message"], "recipient_note": result.get("recipient_note"),
        "revised": result.get("revised", False), "changed": result.get("changed", set()),
    }
    for key in ("walkthrough_index", "reply"):
        if pending.get(key) is not None:
            draft[key] = pending[key]
    return draft


def _set_email_draft(result):
    """Make `result` the open email draft: show it on the panel (or read it out) and ask."""
    global _email_draft
    result["timestamp"] = time.time()
    result["draft_id"] = next(_draft_ids)
    result["nonce"] = uuid.uuid4().hex          # see _send_id
    with _pending_lock:
        _email_draft = result
    result["on_panel"] = _show_email_panel(result)
    log.debug(f"email draft {result['draft_id']} open (on_panel={result['on_panel']})")
    _say(_email_prompt(result) if result["on_panel"] else result.get("message", "Say yes to send or no to cancel."))
    result["timestamp"] = time.time()       # voice-only answer window starts after the question


def _handle_email_reply(text: str) -> bool:
    """Route an utterance while an email draft is open. Returns True if it was handled
    here, False if it should run as a normal command (the draft stays on screen)."""
    global _email_draft
    draft = _email_draft
    on_panel = draft.get("on_panel")

    # Voice-only drafts expire (nothing on screen to remind the user what "yes" means).
    if not on_panel and time.time() - draft["timestamp"] >= SEND_EMAIL_TIMEOUT:
        with _pending_lock:
            if _email_draft is draft:
                _email_draft = None
        log.debug("voice-only email draft expired")
        if classify_confirmation(text) is not None:
            _say("Sorry, that question timed out, so I didn't do anything. Please ask again.")
            return True
        return False

    decision = classify_confirmation(text)
    if decision == "ambiguous":
        _say("Sorry, was that a yes or a no?")
        draft["timestamp"] = time.time()
        return True
    if decision in ("yes", "no"):
        t0_exec = time.time()
        if not _finish_email_draft(send=(decision == "yes")):
            _say("Sorry, that question timed out, so I didn't do anything. Please ask again.")
        log.info(f"[timing] execute (confirmed): {time.time() - t0_exec:.2f}s")
        return True

    if not on_panel and len(text.split()) <= _MIN_EDIT_WORDS:
        # A word or two that isn't yes/no ("yesterday", "hmm") is not an edit
        # instruction - ask again instead of letting the LLM rewrite the email.
        _say("Should I send it? Say yes or no, or tell me what to change.")
        draft["timestamp"] = time.time()
        return True

    address = executor.spoken_email(text)
    if looks_like_valid_email(address):
        # The whole reply is an email address ("john dot doe at gmail dot com"):
        # set it directly - no LLM round trip that could mangle it.
        _apply_draft_edit(draft, {"to": address})
        return True

    # Let the brain decide, seeing the draft: an edit to it, or a separate command?
    intent = _ask_brain(text, context=_draft_context(draft))
    if intent is None:
        draft["timestamp"] = time.time()
        return True                          # error already spoken; draft unchanged
    if intent.get("action") == "edit_draft":
        _apply_draft_edit(draft, intent.get("params") or {})
    else:
        log.debug("email draft is open, but this is a separate command")
        _run_intent(intent)                  # the draft stays open
    return True


_clarification_context = dialog_context.clarification_context
_draft_context = dialog_context.draft_context


def _apply_draft_edit(old, params: dict) -> None:
    """Apply changed fields from the brain's edit_draft (or a spoken address) and show the result."""
    global _email_draft
    fields = ("to", "subject", "body")
    new = {f: params[f] for f in fields if isinstance(params.get(f), str) and params[f].strip()}
    if not new:
        old["timestamp"] = time.time()
        _say("I didn't catch what to change, so the draft is unchanged.")
        return

    to, note = old["to"], old.get("recipient_note")
    if new.get("to") and new["to"] != old["to"]:
        to, note = executor.resolve_recipient(new["to"])     # "send it to Priya instead"
    subject = new.get("subject", old["subject"])
    body = new.get("body", old["body"])
    changed = {f for f, v in (("to", to), ("subject", subject), ("body", body)) if v != old.get(f)}

    if looks_like_valid_email(to):
        result = {
            "needs_confirmation": True, "kind": "send_email", "to": to, "subject": subject, "body": body,
            "recipient_note": note if "to" in changed else None,
            "message": (f"Updated. Sending to {to}, subject: {subject}. It says: "
                        f"{executor._spoken_preview(body)} Say yes to send or no to cancel."),
        }
    else:
        # Bad address: with the panel it stays on screen (red, Send disabled);
        # without it, fall back to asking by voice.
        result = {
            "needs_clarification": True, "action": "email_address_retry", "to": to, "recipient_note": note,
            "message": f"That address doesn't look right: {to}. Can you say the email address again, clearly?",
            "pending": {"subject": subject, "body": body, "walkthrough_index": old.get("walkthrough_index"),
                        "reply": old.get("reply")},
        }
        with _pending_lock:
            _email_draft = None
    for key in ("walkthrough_index", "reply"):
        if old.get(key) is not None:
            result[key] = old[key]
    result["revised"] = True
    result["changed"] = changed
    _handle_result(result)                   # replaces the draft and refreshes the panel


def _handle_result(result):
    global _pending_clarification, _pending_confirmation
    if (isinstance(result, dict) and result.get("needs_clarification")
            and result.get("action") == "email_address_retry" and _get_panel()):
        result = _address_retry_as_draft(result)

    if isinstance(result, dict) and result.get("needs_clarification"):
        _pending_clarification = {
            "timestamp": time.time(),
            "action": result["action"],
            "contact": result.get("contact"),
            "pending": result.get("pending"),
            "question": result.get("message", ""),
        }
        msg = result["message"]
        print(msg)
        
        t0_speak = time.time()
        speak(msg)
        log.info(f"[timing] speak: {time.time() - t0_speak:.2f}s")
        # The answer window starts once the question has been heard, not before.
        _pending_clarification["timestamp"] = time.time()
    elif isinstance(result, dict) and result.get("needs_confirmation") and result.get("kind") == "send_email":
        _set_email_draft(result)
    elif isinstance(result, dict) and result.get("needs_confirmation"):
        result["timestamp"] = time.time()
        with _pending_lock:
            _pending_confirmation = result
        log.debug(f"_pending_confirmation SET to {result.get('kind')} in _handle_result")

        if result.get("kind") == "app_suggestion":
            msg = f"Did you mean {result['suggested']}? Hold the hotkey and say yes or no."
        else:
            msg = result.get("message", "Say yes to confirm or no to cancel.")
        _say(msg)
        # The answer window starts once the question has been heard (TTS can take 10+ s).
        result["timestamp"] = time.time()
    elif isinstance(result, dict) and result.get("needs_followup"):
        msg = result["message"]
        print(msg)
        
        t0_speak = time.time()
        speak(msg)
        log.info(f"[timing] speak: {time.time() - t0_speak:.2f}s")
    elif isinstance(result, dict) and result.get("needs_mail_walkthrough"):
        res = executor.MAIL_WALKTHROUGH["announce"](result["index"])
        _handle_result(res)
        return
    else:
        print(result)
        
        t0_speak = time.time()
        speak(result if isinstance(result, str) else str(result))
        log.info(f"[timing] speak: {time.time() - t0_speak:.2f}s")


def _process_audio(audio: np.ndarray, t_record: float):
    global _pending_confirmation, _pending_clarification
    if not has_speech(audio):
        print("No speech heard (silence or background noise), ignoring.")
        return

    text = transcribe(audio)
    t_transcribe = time.time()
    log.info(f"[timing] transcribe: {t_transcribe - t_record:.2f}s")
    
    if not text:
        print("Didn't catch anything.")
        return

    import re
    # Strip wake word and common phonetic hallucinations from Faster Whisper (e.g. jargis, hrv's, a jar is)
    wake_pattern = r'^(?:hey|hi|hello|okay|ok)?\W*(?:jarvis|jervis|jargis|jarveez|hrv\'?s|hrb\'?s|harvis|travis|a jar is)\b\W*'
    text = re.sub(wake_pattern, '', text, flags=re.IGNORECASE).strip()
    
    if not text:
        print("Heard only wake word, ignoring.")
        return

    print(f"Heard: {text}")
    handle_text(text)


def handle_text(text: str):
    """Everything after speech recognition: a pending question, the open email draft,
    or a new command. Used by voice input and by the typing mode (--type)."""
    global _pending_confirmation, _pending_clarification
    if _pending_clarification and (time.time() - _pending_clarification["timestamp"] < 30.0):
        clar = _pending_clarification
        _pending_clarification = None
        if clar["action"] == "email_address_retry":
            result = RESOLVE_CLARIFICATION["email_address_retry"](text, clar.get("pending"))
            _handle_result(result)
            return
        # Any other question (e.g. "What would you like to say to Rahul?"): let the brain decide
        # whether the reply answers it or is a new command. Found in a status check: "close chrome"
        # said after that question was drafted as the message and copied to the clipboard.
        intent = _ask_brain(text, context=_clarification_context(clar))
        if intent is None:
            return
        params = intent.get("params") or {}
        if intent.get("action") == clar["action"] == "draft_message":
            try:
                result = executor._draft_message_core(params.get("contact") or clar.get("contact"),
                                                      params.get("intent") or text)
            except Exception as e:
                executor._log_failure("draft that message", e)
                result = "Sorry, I couldn't draft that message. Please try again."
            _handle_result(result)
        else:
            log.debug("reply to the question was a separate command")
            _run_intent(intent)
        return
    elif _pending_clarification:
        log.debug("_pending_clarification EXPIRED, clearing it.")
        _pending_clarification = None

    timeout = 15.0
    if _pending_confirmation and _pending_confirmation.get("kind") == "mail_walkthrough":
        timeout = 45.0

    log.debug(f"_pending_confirmation CHECKED in _process_audio: is_set={bool(_pending_confirmation)}")

    if _pending_confirmation and (time.time() - _pending_confirmation["timestamp"] >= timeout):
        log.debug(f"_pending_confirmation EXPIRED (timeout={timeout}s), clearing it.")
        with _pending_lock:
            _pending_confirmation = None
        if classify_confirmation(text) is not None and not _email_draft:
            # A late yes/no must not silently vanish (or be sent to the LLM as a command).
            msg = "Sorry, that question timed out, so I didn't do anything. Please ask again."
            print(msg)
            speak(msg)
            return

    if _pending_confirmation:
        log.debug(f"_pending_confirmation ACTIVE and unexpired (kind: {_pending_confirmation.get('kind')})")
        kind = _pending_confirmation.get("kind")
        
        if kind == "mail_walkthrough":
            index = _pending_confirmation["index"]
            
            norm_text = text.lower().strip().rstrip(".!?")
            words = norm_text.split()
            
            is_cancel = len(words) <= 5 and (norm_text in ["cancel", "stop", "exit", "quit", "done", "that's it", "nothing", "nevermind", "never mind"] or any(w in words for w in ["cancel", "stop", "exit", "quit"]))
            is_skip = len(words) <= 5 and (norm_text in ["next", "skip", "no", "no thanks", "nope"] or any(w in words for w in ["next", "skip", "no", "nope"]))

            if is_cancel:
                # Found in review: "stop" used to read out the next email like "next" did.
                _pending_confirmation = None
                _say("Okay, I'll stop reading your mail.")
                return
            if is_skip:
                _pending_confirmation = None
                _announce_next_email(index)
                return

            # "reply ...", "yes ..." -> a reply straight away; anything else: let the brain decide
            # whether it answers this email or is a separate command (found in review: "open
            # chrome" used to generate an email reply).
            direct = re.match(r"^\s*(?:reply|yes|yeah|answer)\b[\s,.:]*(?:(?:saying|that)\b[\s,.:]*)?(.*)$",
                              text, flags=re.IGNORECASE | re.DOTALL)
            if direct:
                instruction = direct.group(1).strip()
            else:
                email = executor._last_unread_emails[index]
                intent = _ask_brain(text, context=dialog_context.mail_context(email))
                if intent is None:
                    _pending_confirmation["timestamp"] = time.time()
                    return
                if intent.get("action") != "reply_email":
                    log.debug("reply during mail reading was a separate command")
                    _pending_confirmation["timestamp"] = time.time()   # "next" still works afterwards
                    _run_intent(intent)
                    return
                instruction = str((intent.get("params") or {}).get("instruction") or "").strip()

            t0_exec = time.time()
            res = executor.MAIL_WALKTHROUGH["reply"](index, instruction)
            _pending_confirmation = None
            log.info(f"[timing] execute (reply): {time.time() - t0_exec:.2f}s")
            _handle_result(res)
            return

        decision = classify_confirmation(text)

        if decision == "ambiguous":
            # Mixed answer like "yes wait no" - keep the pending action and ask again.
            msg = "Sorry, was that a yes or a no?"
            print(msg)
            speak(msg)
            _pending_confirmation["timestamp"] = time.time()
            return
        elif decision == "yes":
            t0_exec = time.time()
            result = "Okay."
            if kind == "app_suggestion":
                intent = {
                    "action": _pending_confirmation["original_action"],
                    "params": _pending_confirmation["original_params"]
                }
                _pending_confirmation = None
                log.debug("_pending_confirmation CLEARED in app_suggestion confirm")
                result = execute(intent)
            else:
                _pending_confirmation = None
            log.info(f"[timing] execute (confirmed): {time.time() - t0_exec:.2f}s")
            _handle_result(result)
            return
        elif decision == "no":
            # Always clear: a declined action must never be executable by a later "yes".
            _pending_confirmation = None
            log.debug("_pending_confirmation CLEARED after user said no")
            _say("Okay, I won't do that.")
            return
        else:
            _pending_confirmation = None
            log.debug("_pending_confirmation CLEARED (reply was not yes/no)")

    if _email_draft and _handle_email_reply(text):
        return

    quick = quick_replies.quick_reply(text)      # "thank you", "hello", "call Rahul": no AI needed
    if quick:
        _say(quick)
        return

    intent = _ask_brain(text)
    if intent is not None:
        _run_intent(intent)


def _ask_brain(text: str, context: str = None):
    """Text -> structured intent from the brain, or None (the error has been spoken)."""
    try:
        t0_brain = time.time()
        resp = requests.post(f"{BRAIN_URL}/intent", json={"text": text, "context": context},
                             headers=BRAIN_HEADERS, timeout=25)
        if resp.status_code == 502:
            # The brain is fine, but no AI provider answered (and the local model isn't running).
            print("Brain: all AI providers failed (see the brain's console)")
            speak("Sorry, the AI service is unavailable right now.")
            return None
        resp.raise_for_status()
        intent = resp.json()
        log.info(f"[timing] brain API: {time.time() - t0_brain:.2f}s")
    except requests.RequestException as e:
        speak("Sorry, I couldn't reach the brain service.")
        print(f"Error calling brain: {e}")
        return None
    print(f"Intent: {intent}")
    return intent


def _run_intent(intent: dict) -> None:
    t0_exec = time.time()
    if intent.get("action") == "edit_draft":
        result = "There's no email draft open to change."
    elif intent.get("action") == "reply_email":
        result = "I'm not reading an email right now. Say 'check my email' first."
    else:
        result = execute(intent)
    log.info(f"[timing] execute: {time.time() - t0_exec:.2f}s")
    _handle_result(result)


def _handle_command_impl():
    try:
        t0 = time.time()
        audio = record_while_held(HOTKEY)
        t_record = time.time()
        log.info(f"[timing] record_while_held: {t_record - t0:.2f}s")
        _report_audio_status()
        
        _process_audio(audio, t_record)
    except Exception as e:
        print(f"Unexpected error in _handle_command_impl: {e}")
        traceback.print_exc()


def _handle_wake_word_command(score: float = 0.0):
    print(f"\n[wake word] Hey Jarvis detected (score: {score:.3f})")
    import pythoncom
    pythoncom.CoInitialize()
    try:
        t0 = time.time()
        audio = _record_until_silence()
        t_record = time.time()
        log.info(f"[timing] record_until_silence: {t_record - t0:.2f}s")
        _report_audio_status()
        
        _process_audio(audio, t_record)
    except Exception as e:
        print(f"Unexpected error in _handle_wake_word_command: {e}")
        traceback.print_exc()
    finally:
        _busy_lock.release()
        pythoncom.CoUninitialize()



def handle_command():
    global _last_print_time

    if _is_recording:
        # Windows auto-repeats the hotkey ~15-30x/s while it is held down.
        # Those repeats belong to the recording already in progress - ignore silently.
        return

    log.debug(f"handle_command called, lock_held={_busy_lock.locked()}, is_speaking={tts.is_speaking()}")

    if _busy_lock.locked():
        if tts.is_speaking():
            log.debug("branch: INTERRUPT")
            log.debug("calling tts.stop_speaking()...")
            tts.stop_speaking()
            log.debug("tts.stop_speaking() returned. Polling for lock...")
            
            # poll in a short loop (up to 0.5s, checking every 0.05s) for _busy_lock to become available
            t0 = time.time()
            while _busy_lock.locked() and (time.time() - t0) < 0.5:
                time.sleep(0.05)
            log.debug(f"polling finished. lock freed={not _busy_lock.locked()}")
        else:
            log.debug("branch: STILL_PROCESSING (locked, but not speaking)")
            
    if not _busy_lock.acquire(blocking=False):
        if _is_recording:
            # Silently ignore OS auto-repeat events while the user is intentionally holding the key
            return
            
        if time.time() - _last_print_time > 2.0:
            print("Still processing the previous command, ignoring this press.")
            _last_print_time = time.time()
        return
        
    log.debug("branch: NORMAL_START")
        
    def _run_and_release():
        pythoncom.CoInitialize()
        try:
            _handle_command_impl()
        finally:
            _busy_lock.release()
            pythoncom.CoUninitialize()
            
    threading.Thread(target=_run_and_release, daemon=True).start()


_seen_message_ids = set()

def _mail_poll_loop():
    global _seen_message_ids
    import time as _time
    first_run = True
    while True:
        _time.sleep(60)
        try:
            resp = requests.get(f"{BRAIN_URL}/gmail/unread", headers=BRAIN_HEADERS, timeout=20)
            resp.raise_for_status()
            emails = resp.json().get("emails", [])
        except Exception:
            continue  # network hiccup, just try again next cycle

        current_ids = {e["id"] for e in emails}
        if first_run:
            _seen_message_ids = current_ids
            first_run = False
            continue

        new_ones = [e for e in emails if e["id"] not in _seen_message_ids]
        _seen_message_ids = current_ids

        if new_ones and not tts.is_speaking() and not _busy_lock.locked() and _pending_confirmation is None and _email_draft is None and _pending_clarification is None:
            for e in new_ones[:3]:
                sender = e["from"].split("<")[0].strip()
                msg = f"New email from {sender}: {e['subject']}."
                print(f"[auto-announce] {msg}")
                tts.speak(msg)


def typing_loop(read=input) -> None:
    """Type commands instead of speaking them: no microphone, no hotkey, no Whisper.
    Everything after speech recognition (brain, email card, speech output) is the same."""
    print("Typing mode: type a command and press Enter, exactly as you would say it. "
          "Type 'quit' to exit.")
    while True:
        try:
            text = read("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in ("quit", "exit"):
            break
        if not text:
            continue
        with _busy_lock:                     # same lock as voice commands and the panel buttons
            try:
                handle_text(text)
            except Exception:
                traceback.print_exc()


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Voice assistant (Windows client)")
    ap.add_argument("--type", action="store_true",
                    help="type commands instead of speaking (no microphone or hotkey needed)")
    ap.add_argument("--mute", action="store_true", help="print replies instead of speaking them")
    args = ap.parse_args()
    import sys
    # stdout, like the rest of the output, so lines appear in the order they happen.
    logging.basicConfig(level=logging.DEBUG if os.getenv("ASSISTANT_DEBUG") == "1" else logging.INFO,
                        format="%(message)s", stream=sys.stdout)

    global speak
    if args.mute:
        speak = tts.speak = lambda msg: None     # replies are still printed by _say
    tts.warm_up()                    # create the voice while the models load
    # The Windows Search service can take ~12 s to answer its first query: pay that now.
    threading.Thread(target=file_search.warm_up, daemon=True).start()

    if args.type:
        typing_loop()
        return

    _init_models_and_stream()
    threading.Thread(target=_mail_poll_loop, daemon=True).start()
    print(f"Ready. Hold {HOTKEY} and speak a command, or say 'Hey Jarvis'. Ctrl+C to quit.")
    print("(Change the key with ASSISTANT_HOTKEY in .env, e.g. ASSISTANT_HOTKEY=ctrl+shift+j)")
    keyboard.add_hotkey(HOTKEY, handle_command, suppress=False, trigger_on_release=False)
    keyboard.wait()


if __name__ == "__main__":
    main()
