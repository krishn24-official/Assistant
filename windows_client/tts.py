"""
Text-to-speech through one long-lived Windows SAPI voice on a background thread.

Previously every reply started a new process (multiprocessing "spawn" re-imports
hotkey_listener, i.e. Whisper + onnxruntime), which cost ~11 s before any sound.
Now the voice is created once and reused:

- speak(text)      blocks until the text has been spoken (or stopped)
- stop_speaking()  interrupts the current reply and drops queued ones (~50 ms)
- is_speaking()    cheap flag, safe to call from the audio callback

Calls from several threads (a command and the mail poller) are queued and
spoken one after another instead of cutting each other off.
Falls back to pyttsx3 (not interruptible) if SAPI is unavailable.
"""
import queue
import threading

SAPI_RATE = 1                 # -10..10; 1 is close to the old pyttsx3 rate of 185 wpm
_POLL_MS = 50                 # how often a running utterance checks for stop
_SVSF_ASYNC = 1
_SVSF_PURGE = 2

_voice_factory = None         # tests inject a fake voice here


class _Request:
    def __init__(self, text: str):
        self.text = text
        self.done = threading.Event()
        self.cancel = threading.Event()


_queue: "queue.Queue[_Request]" = queue.Queue()
_speaking = threading.Event()
_current = None
_state_lock = threading.Lock()
_worker = None


def _make_voice():
    if _voice_factory is not None:
        return _voice_factory()
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()                 # COM objects belong to the thread that creates them
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    voice.Rate = SAPI_RATE
    return voice


def _speak_with_sapi(voice, req: _Request) -> None:
    voice.Speak(req.text, _SVSF_ASYNC)
    while not voice.WaitUntilDone(_POLL_MS):
        if req.cancel.is_set():
            voice.Speak("", _SVSF_ASYNC | _SVSF_PURGE)   # cut off the current sentence
            return


def _speak_with_pyttsx3(req: _Request) -> None:
    import pyttsx3
    engine = pyttsx3.init()
    engine.setProperty("rate", 185)
    engine.say(req.text)
    engine.runAndWait()


def _run():
    global _current
    try:
        voice = _make_voice()
    except Exception as e:
        print(f"[tts] SAPI unavailable ({e}); falling back to pyttsx3 (cannot be interrupted)")
        voice = None
    while True:
        req = _queue.get()
        with _state_lock:
            _current = req
        try:
            if not req.cancel.is_set():
                _speaking.set()
                if voice is not None:
                    _speak_with_sapi(voice, req)
                else:
                    _speak_with_pyttsx3(req)
        except Exception as e:                    # never let one bad utterance kill the voice
            print(f"[tts] error while speaking: {e}")
        finally:
            _speaking.clear()
            with _state_lock:
                _current = None
            req.done.set()


def _ensure_worker():
    global _worker
    with _state_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, name="tts", daemon=True)
            _worker.start()


def speak(text: str) -> None:
    """Speak `text` and return when it has finished (or was stopped)."""
    if not text or not text.strip():
        return
    _ensure_worker()
    req = _Request(text)
    _queue.put(req)
    req.done.wait()


def is_speaking() -> bool:
    return _speaking.is_set()


def stop_speaking() -> None:
    """Interrupt the current reply and cancel any queued ones."""
    with _queue.mutex:
        for pending in list(_queue.queue):
            pending.cancel.set()
    with _state_lock:
        if _current is not None:
            _current.cancel.set()


def warm_up() -> None:
    """Create the voice now (in the background) so the first reply has no start-up cost."""
    _ensure_worker()
