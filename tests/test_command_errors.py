"""Audit H4/H5: a failing or malformed command must produce a spoken answer,
never silence or a crash."""
from unittest import mock

import pytest
import requests

import executor
from conftest import say


def test_extra_details_from_the_ai_are_ignored():
    with mock.patch.object(executor.subprocess, "Popen") as popen:
        out = executor.execute({"action": "open_app", "params": {"app_name": "chrome", "new_window": True}})
    assert out == "Opening chrome."
    popen.assert_called_once()


@pytest.mark.parametrize("params", [{}, {"query": ""}, {"query": "   "}, {"query": None}, "not a dict", None])
def test_missing_details_are_asked_for(params):
    with mock.patch.object(executor.webbrowser, "open") as web:
        out = executor.execute({"action": "web_search", "params": params})
    assert out == "I didn't catch all the details for that. Please say it again with a bit more detail."
    web.assert_not_called()


def test_unknown_action():
    assert executor.execute({"action": "format_disk", "params": {}}) == "Sorry, I can't do that yet."
    assert executor.execute({}) == "Sorry, I can't do that yet."


def test_network_failure_inside_a_tool_is_spoken():
    with mock.patch.dict("os.environ", {"YOUTUBE_API_KEY": "k"}), \
         mock.patch.object(executor.requests, "get", side_effect=requests.ConnectionError("offline")):
        out = executor.execute({"action": "play_video", "params": {"query": "arijit singh"}})
    assert out == "Sorry, I couldn't play that video. A service didn't respond - please try again."


def test_unexpected_failure_inside_a_tool_is_spoken():
    with mock.patch.object(executor, "open_app", side_effect=ValueError("boom")), \
         mock.patch.dict(executor.DISPATCH, {"open_app": executor.open_app}):
        out = executor.execute({"action": "open_app", "params": {"app_name": "chrome"}})
    assert out == "Sorry, I couldn't open that app."


def test_wrong_type_from_the_ai_is_caught():
    out = executor.execute({"action": "open_app", "params": {"app_name": ["chrome"]}})
    assert out == "Sorry, I couldn't open that app."


def test_no_action_does_not_read_out_the_ai_reasoning(capsys):
    out = executor.execute({"action": "no_action", "params": {"reason": "User expressed gratitude"}})
    assert out == "Sorry, I didn't catch that."
    assert "User expressed gratitude" in capsys.readouterr().out          # still in the console


def test_listener_speaks_when_a_tool_fails(listener, brain):
    """Audit H4 reproduction: the brain dies after /intent while answering a question."""
    brain.intent = {"action": "answer_question", "params": {"question": "who is luffy"}}
    real_post = brain.post

    def post(url, **kw):
        if url.endswith("/answer"):
            raise requests.ConnectionError("brain died")
        return real_post(url, **kw)

    with mock.patch("requests.post", side_effect=post):
        say(listener, "who is luffy")
    assert listener.spoken[-1] == "Sorry, I couldn't answer that. A service didn't respond - please try again."


def test_listener_speaks_when_details_are_missing(listener, brain):
    brain.intent = {"action": "open_app", "params": {}}
    say(listener, "open")
    assert listener.spoken[-1].startswith("I didn't catch all the details")
