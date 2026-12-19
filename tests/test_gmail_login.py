"""The brain must never open a browser sign-in from an HTTP request
(it used to, on every 60 s mail poll, when the login was missing or expired)."""
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from google.auth.exceptions import RefreshError

import executor
import gmail_client
import main
from config import settings


@pytest.fixture()
def local_client():
    with mock.patch.object(settings, "api_token", ""):
        yield TestClient(main.app, client=("127.0.0.1", 50000), raise_server_exceptions=False)


@pytest.fixture()
def no_browser():
    with mock.patch.object(gmail_client.InstalledAppFlow, "from_client_secrets_file") as flow:
        yield flow


def test_missing_login_returns_503_without_opening_browser(local_client, no_browser, tmp_path):
    with mock.patch.object(gmail_client, "TOKEN_PATH", str(tmp_path / "token.json")):
        for path in ["/gmail/unread"]:
            r = local_client.get(path)
            assert r.status_code == 503
            assert "python brain/gmail_client.py" in r.json()["detail"]
        r = local_client.post("/gmail/send", json={"to": "a@b.com", "subject": "s", "body": "b"})
        assert r.status_code == 503
    no_browser.assert_not_called()


def test_expired_login_returns_503_without_opening_browser(local_client, no_browser):
    creds = mock.Mock(valid=False, expired=True, refresh_token="r")
    creds.refresh.side_effect = RefreshError("invalid_grant")
    with mock.patch.object(gmail_client.os.path, "exists", return_value=True), \
         mock.patch.object(gmail_client.Credentials, "from_authorized_user_file", return_value=creds):
        r = local_client.get("/gmail/unread")
    assert r.status_code == 503
    assert "expired" in r.json()["detail"]
    no_browser.assert_not_called()


@pytest.mark.parametrize("content", ["", "not json", "{}"])
def test_empty_or_damaged_token_returns_503_not_500(local_client, no_browser, tmp_path, content):
    """Found in a status check: an empty token.json crashed every Gmail call with a JSON error."""
    token = tmp_path / "token.json"
    token.write_text(content)
    with mock.patch.object(gmail_client, "TOKEN_PATH", str(token)):
        r = local_client.get("/gmail/unread")
    assert r.status_code == 503
    assert "python brain/gmail_client.py" in r.json()["detail"]
    no_browser.assert_not_called()


def test_token_written_atomically(tmp_path):
    token = tmp_path / "token.json"
    creds = mock.Mock()
    creds.to_json.return_value = '{"refresh_token": "x"}'
    with mock.patch.object(gmail_client, "TOKEN_PATH", str(token)):
        gmail_client._save(creds)
    assert token.read_text() == '{"refresh_token": "x"}'
    assert not (tmp_path / "token.json.tmp").exists()


def test_interactive_sign_in_does_open_browser(no_browser, tmp_path):
    no_browser.return_value.run_local_server.return_value.to_json.return_value = "{}"
    with mock.patch.object(gmail_client, "TOKEN_PATH", str(tmp_path / "token.json")), \
         mock.patch.object(gmail_client, "build"):
        gmail_client.get_gmail_service(interactive=True)
    no_browser.assert_called_once()
    assert (tmp_path / "token.json").read_text() == "{}"


def test_client_speaks_friendly_message_when_gmail_not_connected():
    resp = mock.Mock(status_code=503)
    with mock.patch.object(executor.requests, "get", return_value=resp):
        assert executor.check_mail() == executor.GMAIL_NOT_CONNECTED_SPEECH
    with mock.patch.object(executor.requests, "post", return_value=resp):
        sent, said = executor._send_email_confirmed("a@b.com", "s", "b")
        assert not sent and said.startswith("Not sent.")
