"""Email draft panel: voice + buttons + typing must agree on what gets sent."""
import os
import sys
import threading
import time
from unittest import mock

import pytest

import executor
from conftest import say


class FakePanel:
    """Records what the listener asks the panel to do; lets tests click/type."""
    available = True

    def __init__(self):
        self.shown = []
        self.closed = []

    def show_email(self, draft_id, to, subject, body, **cb):
        self.shown.append(dict(draft_id=draft_id, to=to, subject=subject, body=body, **cb))
        return True

    def close(self, status, ok=True, delay_ms=2000):
        self.closed.append((status, ok))

    @property
    def last(self):
        return self.shown[-1]


@pytest.fixture()
def panel(listener):
    p = FakePanel()
    listener._panel = p
    return p


def _draft(listener):
    listener._handle_result(executor.send_email_action("boss@example.com", "Project update", "Report is ready."))


def _sent(post):
    return [c for c in post.call_args_list if c.args and "/gmail/send" in c.args[0]]


def _click(listener, cb, *args):
    """Button callbacks spawn a thread; wait for it."""
    before = set(threading.enumerate())
    cb(*args)
    for t in set(threading.enumerate()) - before:
        t.join(5)


def test_draft_is_shown_and_prompt_is_short(listener, panel):
    _draft(listener)
    shown = panel.last
    assert (shown["to"], shown["subject"], shown["body"]) == ("boss@example.com", "Project update", "Report is ready.")
    assert listener.spoken[-1] == "Here's your draft. Say send, or tell me what to change."


def test_voice_only_fallback_reads_everything(listener):
    listener._panel = False                      # panel could not start
    _draft(listener)
    assert "Report is ready." in listener.spoken[-1]


def test_typed_edit_is_what_voice_send_sends(listener, panel):
    _draft(listener)
    panel.last["on_edit"]("body", "Report is ready. Numbers attached.")
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "send it")
    (call,) = _sent(post)
    assert call.kwargs["json"]["body"] == "Report is ready. Numbers attached."
    assert panel.closed[-1] == ("Sent ✓", True)


def test_send_button_sends_once_even_if_yes_follows(listener, panel):
    _draft(listener)
    with mock.patch.object(executor.requests, "post") as post:
        post.return_value.json.return_value = {"action": "no_action", "params": {"reason": "x"}}
        _click(listener, panel.last["on_send"])
        say(listener, "yes")                      # nothing pending any more: a normal command
    assert len(_sent(post)) == 1
    assert panel.closed[0] == ("Sent ✓", True)


def test_cancel_button_sends_nothing(listener, panel):
    _draft(listener)
    with mock.patch.object(executor.requests, "post") as post:
        _click(listener, panel.last["on_cancel"])
        say(listener, "yes")
    assert not _sent(post)
    assert listener._pending_confirmation is None
    assert panel.closed[0][0].startswith("Cancelled")


def test_typing_restarts_the_clock(listener, panel):
    clock = [1000.0]
    with mock.patch.object(listener.time, "time", lambda: clock[0]):
        _draft(listener)
        remaining = panel.last["remaining"]
        clock[0] += 25
        assert remaining() == pytest.approx(listener.SEND_EMAIL_TIMEOUT - 25)
        panel.last["on_edit"](None, None)        # focus/typing
        assert remaining() == pytest.approx(listener.SEND_EMAIL_TIMEOUT)


def test_panel_timeout_drops_draft_and_closes(listener, panel):
    _draft(listener)
    panel.last["on_timeout"]()
    assert listener._pending_confirmation is None
    assert panel.closed[-1][0].startswith("Timed out")
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "yes")
    assert not _sent(post)


def test_bad_address_typed_in_panel_is_not_sent(listener, panel):
    _draft(listener)
    panel.last["on_edit"]("to", "boss@example")
    with mock.patch.object(executor.requests, "post") as post:
        say(listener, "yes")
    assert not _sent(post)
    assert listener._pending_confirmation is not None           # kept so it can be fixed
    assert "doesn't look right" in listener.spoken[-1]


def test_voice_edit_refreshes_panel_and_highlights_change(listener, panel):
    _draft(listener)
    with mock.patch.object(executor.requests, "post") as post:
        post.return_value.json.return_value = {"to": "boss@example.com", "subject": "Monday meeting",
                                               "body": "Report is ready."}
        say(listener, "change the subject to monday meeting")
    assert panel.last["subject"] == "Monday meeting"
    assert panel.last["changed"] == {"subject"}
    assert listener.spoken[-1] == "Updated. Say send, or tell me what to change."


def test_failed_voice_edit_keeps_the_draft(listener, panel):
    _draft(listener)
    with mock.patch.object(executor.requests, "post", side_effect=executor.requests.ConnectionError("down")):
        say(listener, "change the subject to monday meeting")
    assert listener._pending_confirmation["subject"] == "Project update"
    assert "The draft is unchanged." in listener.spoken[-1]


# ---- the real Tk window -------------------------------------------------------

def test_real_panel_round_trip():
    if os.name != "nt":
        pytest.skip("Windows desktop only")
    from confirm_panel import ConfirmPanel
    p = ConfirmPanel()
    if not p.available:
        pytest.skip("no display")
    events = []
    p.show_email(7, "a@b.com", "Hi", "Body text",
                 on_edit=lambda f, v: events.append(("edit", f, v)),
                 on_send=lambda: events.append(("send",)),
                 on_cancel=lambda: events.append(("cancel",)),
                 remaining=lambda: 20.0, on_timeout=lambda: events.append(("timeout",)),
                 total_seconds=30)
    time.sleep(0.3)
    assert p.call(lambda: (p.to.get(), p.subject.get(), p._get(p.body))) == ("a@b.com", "Hi", "Body text")
    assert p.call(lambda: p.root.state()) == "normal"            # visible

    # Typing an invalid address disables Send, and a click then does nothing.
    p.call(lambda: (p.to.delete(0, "end"), p.to.insert(0, "a@b"), p._edited("to")))
    assert p.call(lambda: p.send_btn.cget("state")) == "disabled"
    p.call(lambda: p.send_btn.invoke())
    assert ("send",) not in events
    assert ("edit", "to", "a@b") in events

    # Fixing it re-enables Send; clicking reports a send.
    p.call(lambda: (p.to.delete(0, "end"), p.to.insert(0, "a@b.com"), p._edited("to")))
    p.call(lambda: p.send_btn.invoke())
    assert ("send",) in events

    p.close("Sent", ok=True, delay_ms=100)
    time.sleep(0.5)
    assert p.call(lambda: p.root.state()) == "withdrawn"         # closed automatically
