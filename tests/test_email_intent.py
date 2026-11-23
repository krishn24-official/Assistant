"""Emails without a spoken subject must still become a draft (found in live testing:
the model used answer_question to ask for a subject, then answered itself)."""
import pytest

import executor
from schemas import TOOLS_OPENAI_FORMAT
import llm_providers


def _tool(name):
    return next(t["function"] for t in TOOLS_OPENAI_FORMAT if t["function"]["name"] == name)


def test_subject_is_optional_in_schema():
    assert _tool("send_email")["parameters"]["required"] == ["to", "body"]


def test_schema_no_longer_tells_model_to_ask():
    assert "ask what they want" not in _tool("send_email")["description"]
    assert "never use it" in llm_providers.SYSTEM_PROMPT and "missing details" in llm_providers.SYSTEM_PROMPT


@pytest.mark.parametrize("body,expected", [
    ("hello from Jarvis.", "Hello from Jarvis"),
    ("the report is ready and the numbers are attached", "The report is ready and the..."),
    ("", "(no subject)"),
])
def test_default_subject(body, expected):
    assert executor.default_subject(body) == expected


def test_dispatch_without_subject_makes_a_draft():
    r = executor.execute({"action": "send_email", "params": {"to": "a@b.com", "body": "hello from Jarvis."}})
    assert r["needs_confirmation"] and r["subject"] == "Hello from Jarvis"


def test_empty_subject_is_filled_but_spoken_subject_kept():
    assert executor.send_email_action("a@b.com", "", "see you soon")["subject"] == "See you soon"
    assert executor.send_email_action("a@b.com", "Lunch", "see you soon")["subject"] == "Lunch"


def test_extra_fields_from_model_do_not_crash():
    r = executor.execute({"action": "send_email",
                          "params": {"to": "a@b.com", "body": "hi", "cc": "x@y.com", "tone": "formal"}})
    assert r["needs_confirmation"]
