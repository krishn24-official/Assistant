"""Regression tests for brain API access control (audit C2)."""
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import main
from config import settings

# Every route that exists, with a request that would otherwise reach the handler.
ROUTES = [
    ("get", "/health", None),
    ("get", "/docs", None),
    ("post", "/intent", {"text": "open chrome"}),
    ("post", "/gmail/send", {"to": "a@b.com", "subject": "s", "body": "b"}),
    ("get", "/gmail/unread", None),
    ("post", "/gmail/mark-read", {"message_id": "1"}),
    ("post", "/answer", {"question": "q"}),
    ("post", "/draft-message", {"contact": "c", "intent": "i"}),
    ("post", "/remember", {"contact": "c", "text": "t"}),
    ("get", "/style/mom", None),
    ("post", "/generate-reply", {"original_subject": "s", "original_snippet": "x", "instruction": "i"}),
    ("post", "/revise-email", {"to": "a@b.com", "subject": "s", "body": "b", "instruction": "i"}),
]


def _client(host):
    return TestClient(main.app, client=(host, 50000), raise_server_exceptions=False)


@pytest.fixture()
def no_side_effects():
    """Make sure nothing real happens if a request were let through."""
    with mock.patch.object(main.gmail_client, "send_email") as send, \
         mock.patch.object(main.gmail_client, "list_unread", return_value=[]), \
         mock.patch.object(main.gmail_client, "mark_as_read"), \
         mock.patch.object(main, "parse_intent", return_value={"action": "no_action", "params": {}}), \
         mock.patch.object(main, "generate_text", return_value="x"), \
         mock.patch.object(main.memory, "remember_message"), \
         mock.patch.object(main.memory, "get_style_examples", return_value=[]):
        yield send


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_lan_client_is_refused_without_token_config(method, path, body, no_side_effects):
    with mock.patch.object(settings, "api_token", ""):
        r = getattr(_client("192.168.1.50"), method)(path, **({"json": body} if body else {}))
    assert r.status_code == 403
    no_side_effects.assert_not_called()


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_localhost_is_allowed_without_token_config(method, path, body, no_side_effects):
    with mock.patch.object(settings, "api_token", ""):
        r = getattr(_client("127.0.0.1"), method)(path, **({"json": body} if body else {}))
    assert r.status_code not in (401, 403)


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_token_required_when_configured(method, path, body, no_side_effects):
    with mock.patch.object(settings, "api_token", "s3cret-token"):
        client = _client("192.168.1.50")
        kwargs = {"json": body} if body else {}
        missing = getattr(client, method)(path, **kwargs)
        wrong = getattr(client, method)(path, headers={"X-Assistant-Token": "nope"}, **kwargs)
        right = getattr(client, method)(path, headers={"X-Assistant-Token": "s3cret-token"}, **kwargs)
    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert right.status_code not in (401, 403)


def test_token_also_required_from_localhost_when_configured(no_side_effects):
    with mock.patch.object(settings, "api_token", "s3cret-token"):
        r = _client("127.0.0.1").post("/gmail/send", json={"to": "a@b.com", "subject": "s", "body": "b"})
    assert r.status_code == 401
    no_side_effects.assert_not_called()
