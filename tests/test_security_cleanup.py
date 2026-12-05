"""Security audit items 3, 6, 7, 8."""
import os
import subprocess
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import executor
import gmail_client
import llm_providers
import main
from config import settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---- 3: personal database never committed --------------------------------------------

def test_database_is_ignored_by_git():
    out = subprocess.run(["git", "check-ignore", "brain/assistant_memory.db"], cwd=ROOT,
                         capture_output=True, text=True)
    assert out.returncode == 0, "brain/assistant_memory.db must be in .gitignore"


# ---- 6: no internal details in error responses ---------------------------------------

@pytest.fixture()
def client():
    with mock.patch.object(settings, "api_token", ""):
        yield TestClient(main.app, client=("127.0.0.1", 50000), raise_server_exceptions=False)


LEAKY = ('all providers failed: [\'groq 429: {"error":{"message":"Rate limit reached for model in '
         'organization `org_01SECRETORGID` service tier on_demand"}}\']')


@pytest.mark.parametrize("method,path,body,patch_target", [
    ("post", "/intent", {"text": "x"}, "parse_intent"),
    ("post", "/answer", {"question": "x"}, "generate_text"),
    ("post", "/draft-message", {"contact": "c", "intent": "i"}, "generate_text"),
    ("post", "/revise-email", {"to": "a@b.com", "subject": "s", "body": "b", "instruction": "i"}, "generate_text"),
])
def test_ai_failure_does_not_leak_provider_details(client, method, path, body, patch_target):
    with mock.patch.object(main, patch_target, side_effect=llm_providers.ProviderError(LEAKY)), \
         mock.patch.object(main.memory, "get_style_examples", return_value=[]):
        r = getattr(client, method)(path, json=body)
    assert r.status_code == 502
    assert r.json()["detail"] == main.AI_UNAVAILABLE
    assert "org_" not in r.text and "groq" not in r.text


def test_generate_reply_failure_does_not_leak(client):
    with mock.patch("llm_providers.generate_text", side_effect=llm_providers.ProviderError(LEAKY)):
        r = client.post("/generate-reply", json={"original_subject": "s", "original_snippet": "x", "instruction": "i"})
    assert r.status_code == 502 and "org_" not in r.text


@pytest.mark.parametrize("method,path,body,fn", [
    ("get", "/gmail/unread", None, "list_unread"),
    ("post", "/gmail/send", {"to": "a@b.com", "subject": "s", "body": "b"}, "send_email"),
    ("post", "/gmail/mark-read", {"message_id": "1"}, "mark_as_read"),
])
def test_gmail_failure_does_not_leak_paths(client, method, path, body, fn):
    err = FileNotFoundError(r"C:\Users\someone\secret\path\token.json not found")
    with mock.patch.object(gmail_client, fn, side_effect=err):
        r = getattr(client, method)(path, **({"json": body} if body else {}))
    assert r.status_code == 500
    assert r.json()["detail"] == main.GMAIL_FAILED
    assert "Users" not in r.text and "token.json" not in r.text


def test_gmail_not_connected_still_gives_sign_in_instructions(client):
    with mock.patch.object(gmail_client, "list_unread",
                           side_effect=gmail_client.GmailNotConnected(gmail_client.SIGN_IN_HINT)):
        r = client.get("/gmail/unread")
    assert r.status_code == 503 and "python brain/gmail_client.py" in r.json()["detail"]


def test_listener_says_ai_unavailable_not_brain_unreachable(listener):
    resp = mock.Mock(status_code=502)
    with mock.patch("requests.post", return_value=resp):
        assert listener._ask_brain("open chrome") is None
    assert listener.spoken[-1] == "Sorry, the AI service is unavailable right now."


# ---- 7: folder names from the AI can't point outside the chosen folder ------------------

@pytest.fixture()
def home(tmp_path):
    for d in ("Desktop", "Documents", "Downloads"):
        (tmp_path / d).mkdir()
    with mock.patch.object(executor.os.path, "expanduser", return_value=str(tmp_path)):
        yield tmp_path


def _all_dirs(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_dir())


@pytest.mark.parametrize("bad", [
    r"..\..\escaped", "../escaped", r"C:\Windows\evil", "/etc/evil", r"\\server\share",
    "a\\b", "a/b", "..", ".", "", "   ", "con", "NUL", "com1.txt", "LPT9", "what?", "a*b", "x:y", 'q"t',
    "pipe|name", "tab\tname", "x" * 101,
])
def test_unsafe_names_are_refused_and_nothing_is_created(home, bad):
    before = _all_dirs(home)
    reply = executor.create_folder(bad, "desktop")
    assert reply.startswith("I can't create a folder")
    assert _all_dirs(home) == before


@pytest.mark.parametrize("good,expected", [
    ("Projects", "Projects"), ("Tax 2026", "Tax 2026"), ("notes.v2", "notes.v2"),
    ("trailing dots...", "trailing dots"), ("  spaced  ", "spaced"), ("console", "console"),
])
def test_plain_names_are_created_inside_the_base(home, good, expected):
    reply = executor.create_folder(good, "documents")
    assert reply == f"Created folder '{expected}' in documents."
    assert (home / "Documents" / expected).is_dir()


def test_unknown_location_falls_back_to_desktop(home):
    assert executor.create_folder("x", "../../windows") == "Created folder 'x' in desktop."
    assert (home / "Desktop" / "x").is_dir()


def test_existing_folder(home):
    executor.create_folder("Same", "desktop")
    assert executor.create_folder("Same", "desktop") == "A folder named 'Same' already exists there."


def test_extra_llm_fields_do_not_crash(home):
    assert executor.execute({"action": "create_folder", "params": {"name": "A", "color": "blue"}}).startswith("Created")


# ---- 8: pins match the installed, tested versions; no known-vulnerable Starlette -------

def test_requirements_pins_are_satisfied_by_installed_versions():
    from importlib.metadata import version
    from packaging.requirements import Requirement
    for line in open(os.path.join(ROOT, "requirements.txt")):
        line = line.split("#")[0].strip()
        if line:
            r = Requirement(line)
            assert r.specifier.contains(version(r.name), prereleases=True), f"{r.name} {version(r.name)} vs {r.specifier}"


def test_starlette_has_the_multipart_fix():
    from importlib.metadata import version
    from packaging.version import Version
    assert Version(version("starlette")) >= Version("0.40.0")
