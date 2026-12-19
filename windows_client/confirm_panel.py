"""
Always-on-top draft card shown while an email waits for confirmation.

The user can read exactly what will be sent, edit any field by typing, and
press Send / Cancel - or keep using voice. Edits are written back to the
pending draft immediately, so voice "send" and the Send button both send
exactly what is on screen.

Tk runs in its own daemon thread. Every public method is thread-safe and
returns immediately; work is queued to the Tk thread. Callbacks passed to
show_email() are invoked ON THE TK THREAD and must return quickly.
"""
import queue
import re
import threading
import tkinter as tk
from typing import Callable, Iterable, Optional

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Neutral slate palette with a blue accent; one "changed" highlight colour.
C = {
    "bg": "#f7f8fa", "card": "#ffffff", "fg": "#18212b", "muted": "#5b6675",
    "line": "#d9dee5", "accent": "#1f5fae", "accent_fg": "#ffffff",
    "changed": "#fff4c2", "error": "#b3261e", "ok": "#1e7a46", "bar_bg": "#e6eaf0",
}
FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_TITLE = ("Segoe UI Semibold", 11)

WIDTH, HEIGHT = 440, 380
MARGIN_X, MARGIN_Y = 24, 72          # keep clear of the taskbar
HIGHLIGHT_MS = 2500
TICK_MS = 200


def _enable_dpi_awareness():
    """Without this, Windows bitmap-stretches Tk windows on scaled displays (blurry text)."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


class ConfirmPanel:
    def __init__(self):
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._ready = threading.Event()
        self._ok = False
        self._draft_id = None
        self._cb = {}
        self._total = 30.0
        self._closing = False
        self._hide_job = None
        self._thread = threading.Thread(target=self._run, name="confirm-panel", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    # ------------------------------------------------------------ public API
    @property
    def available(self) -> bool:
        return self._ok

    def show_email(self, draft_id, to: str, subject: str, body: str, *,
                   changed: Iterable[str] = (),
                   on_edit: Callable[[Optional[str], Optional[str]], None],
                   on_send: Callable[[], None],
                   on_cancel: Callable[[], None],
                   remaining: Callable[[], Optional[float]],
                   on_timeout: Callable[[], None],
                   total_seconds: float = 30.0,
                   notice: Optional[str] = None) -> bool:
        """Show (or refresh) the card for a draft. Returns False if no display.
        `notice` replaces the hint with a red message, e.g. why the last send failed."""
        if not self._ok:
            return False
        self._q.put(("show", dict(draft_id=draft_id, to=to, subject=subject, body=body,
                                  changed=set(changed), on_edit=on_edit, on_send=on_send,
                                  on_cancel=on_cancel, remaining=remaining,
                                  on_timeout=on_timeout, total=total_seconds, notice=notice)))
        return True

    def close(self, status: str, ok: bool = True, delay_ms: int = 2000) -> None:
        """Show a final status line, then hide the card after delay_ms."""
        if self._ok:
            self._q.put(("close", status, ok, delay_ms))

    def call(self, fn, timeout: float = 5.0):
        """Run fn() on the Tk thread and return its result (used by tests)."""
        done = threading.Event()
        box = {}

        def run():
            try:
                box["v"] = fn()
            except Exception as e:  # pragma: no cover - surfaced to caller
                box["e"] = e
            done.set()

        self._q.put(("call", run))
        if not done.wait(timeout):
            raise TimeoutError("confirm panel did not respond")
        if "e" in box:
            raise box["e"]
        return box.get("v")

    # ------------------------------------------------------------ Tk thread
    def _run(self):
        _enable_dpi_awareness()
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self._ready.set()          # no display: panel stays unavailable
            return
        # Physical pixels per logical (96-dpi) pixel, e.g. 1.25 at 125% display scaling.
        self._scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self._build()
        self.root.withdraw()
        self._ok = True
        self._ready.set()
        self.root.after(50, self._poll)
        self.root.after(TICK_MS, self._tick)
        self.root.mainloop()

    def _build(self):
        r = self.root
        r.title("Jarvis - email draft")
        r.configure(bg=C["line"])
        r.attributes("-topmost", True)
        r.resizable(False, False)
        r.protocol("WM_DELETE_WINDOW", self._cancel_clicked)

        card = tk.Frame(r, bg=C["card"], padx=16, pady=12)
        card.pack(fill="both", expand=True, padx=1, pady=1)
        card.columnconfigure(1, weight=1)

        head = tk.Frame(card, bg=C["card"])
        head.grid(row=0, column=0, columnspan=2, sticky="ew")
        tk.Label(head, text="✉  Email draft", font=FONT_TITLE, bg=C["card"], fg=C["fg"]).pack(side="left")
        self.countdown = tk.Label(head, text="", font=FONT_SMALL, bg=C["card"], fg=C["muted"])
        self.countdown.pack(side="right")

        self.bar = tk.Canvas(card, height=3, bg=C["bar_bg"], highlightthickness=0, bd=0)
        self.bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 10))
        self.bar_fill = self.bar.create_rectangle(0, 0, 0, 3, fill=C["accent"], width=0)

        def label(row, text):
            tk.Label(card, text=text, font=FONT_SMALL, bg=C["card"], fg=C["muted"]).grid(
                row=row, column=0, sticky="nw", pady=(4, 0), padx=(0, 8))

        def entry(row):
            # The frame draws the border so the text gets inner padding (tk.Entry has none).
            box = tk.Frame(card, bg=C["card"], highlightthickness=1, highlightbackground=C["line"],
                           highlightcolor=C["accent"])
            box.grid(row=row, column=1, sticky="ew", pady=2)
            e = tk.Entry(box, font=FONT, bg=C["card"], fg=C["fg"], relief="flat", bd=0,
                         insertbackground=C["fg"], disabledbackground=C["bg"])
            e.pack(fill="x", padx=6, pady=4)
            e.box = box
            return e

        label(2, "To")
        self.to = entry(2)
        self.to_error = tk.Label(card, text="", font=FONT_SMALL, bg=C["card"], fg=C["error"])
        self.to_error.grid(row=3, column=1, sticky="w")
        label(4, "Subject")
        self.subject = entry(4)
        label(5, "Body")
        self.body = tk.Text(card, font=FONT, height=7, wrap="word", bg=C["card"], fg=C["fg"],
                            relief="flat", bd=0, highlightthickness=1, highlightcolor=C["accent"],
                            highlightbackground=C["line"], insertbackground=C["fg"], padx=6, pady=4)
        self.body.grid(row=5, column=1, sticky="nsew", pady=(6, 2))
        card.rowconfigure(5, weight=1)

        self.hint = tk.Label(card, text='Say "send", or tell me what to change. You can also type here.',
                             font=FONT_SMALL, bg=C["card"], fg=C["muted"], anchor="w", justify="left",
                             wraplength=int((WIDTH - 40) * self._scale))
        self.hint.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(8, 6))

        btns = tk.Frame(card, bg=C["card"])
        btns.grid(row=7, column=0, columnspan=2, sticky="e")
        self.cancel_btn = tk.Button(btns, text="Cancel", font=FONT, width=9, relief="solid", bd=1,
                                    bg=C["card"], fg=C["fg"], activebackground=C["bg"],
                                    command=self._cancel_clicked, cursor="hand2")
        self.cancel_btn.pack(side="left", padx=(0, 8))
        self.send_btn = tk.Button(btns, text="Send ✓", font=("Segoe UI Semibold", 10), width=9,
                                  relief="flat", bd=0, bg=C["accent"], fg=C["accent_fg"],
                                  activebackground="#174a88", activeforeground=C["accent_fg"],
                                  disabledforeground="#c9d6e8", command=self._send_clicked, cursor="hand2")
        self.send_btn.pack(side="left", ipady=2)

        self._defaults = {w: w.cget("bg") for w in (self.to, self.subject, self.body)}
        for field, w in (("to", self.to), ("subject", self.subject), ("body", self.body)):
            w.bind("<KeyRelease>", lambda e, f=field: self._edited(f))
            w.bind("<FocusIn>", lambda e: self._activity())
        r.bind("<Escape>", lambda e: self._cancel_clicked())

    def _poll(self):
        try:
            while True:
                msg = self._q.get_nowait()
                getattr(self, "_do_" + msg[0])(*msg[1:])
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    def _do_call(self, fn):
        fn()

    def _do_show(self, d):
        if self._hide_job:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None
        self._closing = False
        self._draft_id = d["draft_id"]
        self._cb = d
        self._total = d["total"]

        self._set(self.to, d["to"])
        self._set(self.subject, d["subject"])
        self._set(self.body, d["body"])
        for w in (self.to, self.subject, self.body):
            w.configure(state="normal")
        self.cancel_btn.configure(state="normal")
        if d.get("notice"):
            self.hint.configure(text=d["notice"], fg=C["error"])
        else:
            self.hint.configure(text='Say "send", or tell me what to change. You can also type here.', fg=C["muted"])
        self._validate()

        for field in d["changed"]:
            w = getattr(self, field, None)
            if w is not None:
                self._paint(w, C["changed"])
                self.root.after(HIGHLIGHT_MS, lambda w=w: self._paint(w, self._defaults[w]))

        s = self._scale
        w, h = int(WIDTH * s), int(HEIGHT * s)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{sw - w - int(MARGIN_X * s)}+{sh - h - int(MARGIN_Y * s)}")
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)

    def _paint(self, w, color):
        """Background for a field, including the padded border frame around entries."""
        w.configure(bg=color)
        if hasattr(w, "box"):
            w.box.configure(bg=color)

    def _do_close(self, status, ok, delay_ms):
        self._closing = True
        self._draft_id = None
        for w in (self.to, self.subject, self.body):
            w.configure(state="disabled")
        self._set_send_enabled(False)
        self.cancel_btn.configure(state="disabled")
        self.countdown.configure(text="")
        self.bar.coords(self.bar_fill, 0, 0, 0, 3)
        self.hint.configure(text=status, fg=C["ok"] if ok else C["error"])
        if self._hide_job:
            self.root.after_cancel(self._hide_job)
        self._hide_job = self.root.after(delay_ms, self._hide)

    def _hide(self):
        self._hide_job = None
        self.root.withdraw()

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _get(w) -> str:
        return w.get("1.0", "end-1c") if isinstance(w, tk.Text) else w.get()

    @staticmethod
    def _set(w, value: str):
        w.configure(state="normal")
        if isinstance(w, tk.Text):
            w.delete("1.0", "end")
            w.insert("1.0", value)
        else:
            w.delete(0, "end")
            w.insert(0, value)

    def _validate(self) -> bool:
        valid = bool(EMAIL_RE.match(self.to.get().strip()))
        self.to_error.configure(text="" if valid else "This address doesn't look right.")
        self.to.box.configure(highlightbackground=C["line"] if valid else C["error"])
        self._set_send_enabled(valid and not self._closing)
        return valid

    def _set_send_enabled(self, enabled: bool):
        self.send_btn.configure(state="normal" if enabled else "disabled",
                                bg=C["accent"] if enabled else C["line"],
                                cursor="hand2" if enabled else "arrow")

    def _edited(self, field):
        if self._draft_id is None:
            return
        if field == "to":
            self._validate()
        self._cb["on_edit"](field, self._get(getattr(self, field)))

    def _activity(self):
        if self._draft_id is not None:
            self._cb["on_edit"](None, None)

    def _send_clicked(self):
        if self._draft_id is None or not self._validate():
            return
        self._set_send_enabled(False)
        self.cancel_btn.configure(state="disabled")
        self.hint.configure(text="Sending…", fg=C["muted"])
        self._cb["on_send"]()

    def _cancel_clicked(self):
        if self._draft_id is None:
            self.root.withdraw()
            return
        self._set_send_enabled(False)
        self.cancel_btn.configure(state="disabled")
        self._cb["on_cancel"]()

    def _tick(self):
        try:
            if self._draft_id is not None and not self._closing:
                left = self._cb["remaining"]()
                if left is None:
                    self.countdown.configure(text="")
                elif left <= 0:
                    self._cb["on_timeout"]()
                else:
                    self.countdown.configure(text=f"{int(left + 0.999)}s")
                    width = self.bar.winfo_width()
                    self.bar.coords(self.bar_fill, 0, 0, width * min(1.0, left / self._total), 3)
        finally:
            self.root.after(TICK_MS, self._tick)
