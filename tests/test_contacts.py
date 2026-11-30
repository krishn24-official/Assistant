"""Say a name instead of spelling an address: contacts from sent mail (headers only)."""
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import contacts
import executor
import gmail_client
import main
from config import settings
from conftest import say
from test_draft_panel import FakePanel

DATA = {
    "self": "me@example.com",
    "updated": 0,
    "contacts": [
        {"name": "Rahul Verma", "email": "rahul.verma@work.com", "count": 9},
        {"name": "Rahul Office", "email": "rahul@office.in", "count": 2},
        {"name": "Priya Sharma", "email": "priya.sharma@gmail.com", "count": 5},
        {"name": "", "email": "ankit.k@college.edu", "count": 1},
        {"name": "Mom", "email": "mom1960@gmail.com", "count": 7},
    ],
}


@pytest.mark.parametrize("spoken,first", [
    ("Priya", "priya.sharma@gmail.com"),
    ("priya sharma", "priya.sharma@gmail.com"),
    ("Pria", "priya.sharma@gmail.com"),              # misheard
    ("ankit", "ankit.k@college.edu"),                # from the address, no display name
    ("mom", "mom1960@gmail.com"),
    ("Rahul", "rahul.verma@work.com"),               # most-emailed Rahul first
])
def test_resolve_names(spoken, first):
    assert contacts.resolve(spoken, DATA)[0]["email"] == first


@pytest.mark.parametrize("spoken", ["me", "myself", "my email", "Myself."])
def test_resolve_self(spoken):
    m = contacts.resolve(spoken, DATA)
    assert m == [{"name": "you", "email": "me@example.com", "self": True}]


def test_two_rahuls_are_both_returned():
    assert [m["name"] for m in contacts.resolve("rahul", DATA)] == ["Rahul Verma", "Rahul Office"]


@pytest.mark.parametrize("spoken", ["Vikram", "", "a"])
def test_no_match(spoken):
    assert contacts.resolve(spoken, DATA) == []


def test_hint_names_skip_blank_names():
    assert contacts.hint_names(DATA) == ["Rahul Verma", "Rahul Office", "Priya Sharma", "Mom"]


# ---- building the list from Gmail (headers only) -----------------------------------

class FakeBatch:
    def __init__(self, callback, responses):
        self.cb, self.responses, self.ids = callback, responses, []

    def add(self, request):
        self.ids.append(request)

    def execute(self):
        for mid in self.ids:
            self.cb(mid, self.responses[mid], None)


def _fake_service(responses):
    svc = mock.Mock()
    msgs = svc.users.return_value.messages.return_value
    msgs.list.return_value.execute.return_value = {"messages": [{"id": i} for i in responses]}
    msgs.get.side_effect = lambda userId, id, format, metadataHeaders: (
        id if format == "metadata" and metadataHeaders == ["To", "Cc"] else pytest.fail("must read headers only"))
    svc.new_batch_http_request.side_effect = lambda callback: FakeBatch(callback, responses)
    return svc


def test_sent_recipients_counted_from_headers():
    def msg(to, cc="", when=1):
        hdrs = [{"name": "To", "value": to}] + ([{"name": "Cc", "value": cc}] if cc else [])
        return {"payload": {"headers": hdrs}, "internalDate": str(when)}

    responses = {
        "1": msg('"Priya Sharma" <Priya.Sharma@gmail.com>', cc="rahul@office.in", when=5),
        "2": msg("priya.sharma@gmail.com, Rahul Verma <rahul.verma@work.com>", when=9),
        "3": msg("Priya <priya.sharma@gmail.com>", when=3),
    }
    with mock.patch.object(gmail_client, "get_gmail_service", return_value=_fake_service(responses)):
        people = gmail_client.list_sent_recipients()
    assert people[0] == {"name": "Priya Sharma", "email": "priya.sharma@gmail.com", "count": 3, "last": 9}
    assert {p["email"] for p in people} == {"priya.sharma@gmail.com", "rahul@office.in", "rahul.verma@work.com"}


def test_cache_is_reused_and_manual_entries_survive_refresh(tmp_path):
    path = tmp_path / "contacts.json"
    with mock.patch.object(contacts, "CACHE_PATH", str(path)), \
         mock.patch.object(gmail_client, "get_profile_email", return_value="me@example.com"), \
         mock.patch.object(gmail_client, "list_sent_recipients", return_value=[DATA["contacts"][0]]) as sent:
        contacts.load()
        contacts.load()
        assert sent.call_count == 1                                   # second call used the cache
        import json
        d = json.loads(path.read_text())
        d["contacts"].append({"name": "Dentist", "email": "dentist@clinic.com", "manual": True})
        path.write_text(json.dumps(d))
        data = contacts.load(refresh=True)
    assert any(c["email"] == "dentist@clinic.com" for c in data["contacts"])


def test_old_cache_used_when_gmail_is_disconnected(tmp_path):
    """Found in a status check: a week-old cache + expired Gmail login = no contact lookup at all."""
    import json
    path = tmp_path / "contacts.json"
    path.write_text(json.dumps(dict(DATA, updated=0)))          # very old
    with mock.patch.object(contacts, "CACHE_PATH", str(path)), \
         mock.patch.object(gmail_client, "get_profile_email", side_effect=gmail_client.GmailNotConnected("x")):
        data = contacts.load()
    assert contacts.resolve("priya", data)[0]["email"] == "priya.sharma@gmail.com"


def test_no_cache_and_no_gmail_still_reports_not_connected(tmp_path):
    with mock.patch.object(contacts, "CACHE_PATH", str(tmp_path / "none.json")), \
         mock.patch.object(gmail_client, "get_profile_email", side_effect=gmail_client.GmailNotConnected("x")):
        with pytest.raises(gmail_client.GmailNotConnected):
            contacts.load()


# ---- API ----------------------------------------------------------------------------

@pytest.fixture()
def api():
    with mock.patch.object(settings, "api_token", ""), \
         mock.patch.object(contacts, "load", return_value=DATA):
        yield TestClient(main.app, client=("127.0.0.1", 50000))


def test_resolve_endpoint(api):
    assert api.post("/contacts/resolve", json={"name": "priya"}).json()["matches"][0]["email"] == "priya.sharma@gmail.com"


def test_contacts_endpoint_returns_names_not_addresses(api):
    body = api.get("/contacts").json()
    assert body["count"] == 5 and "Priya Sharma" in body["names"]
    assert "@" not in str(body["names"])


def test_endpoints_503_when_gmail_not_connected():
    with mock.patch.object(settings, "api_token", ""), \
         mock.patch.object(contacts, "load", side_effect=gmail_client.GmailNotConnected("x")):
        c = TestClient(main.app, client=("127.0.0.1", 50000))
        assert c.get("/contacts").status_code == 503
        assert c.post("/contacts/resolve", json={"name": "x"}).status_code == 503


# ---- client: "email Priya" fills the card ---------------------------------------------

def _resolver(matches):
    def post(url, **kw):
        r = mock.Mock(status_code=200)
        r.json.return_value = {"matches": matches} if "/contacts/resolve" in url else {}
        return r
    return post


def test_name_becomes_address_in_draft():
    with mock.patch.object(executor.requests, "post", side_effect=_resolver(
            [{"name": "Priya Sharma", "email": "priya.sharma@gmail.com"}])):
        r = executor.send_email_action("Priya", "", "the report is ready")
    assert r["needs_confirmation"] and r["to"] == "priya.sharma@gmail.com"
    assert r["recipient_note"] == "to Priya Sharma"


def test_real_address_is_not_looked_up():
    with mock.patch.object(executor.requests, "post") as post:
        executor.send_email_action("a@b.com", "s", "b")
    post.assert_not_called()


def test_unknown_name_keeps_card_open_with_message(listener):
    listener._panel = FakePanel()
    with mock.patch.object(executor.requests, "post", side_effect=_resolver([])):
        listener._handle_result(executor.send_email_action("Vikram", "", "hi"))
    assert listener._panel.last["to"] == "Vikram"
    assert listener.spoken[-1] == "I couldn't find Vikram in your contacts. Type the address on screen, or say it."


def test_spoken_prompt_names_the_person_and_mentions_others(listener):
    listener._panel = FakePanel()
    with mock.patch.object(executor.requests, "post", side_effect=_resolver([
            {"name": "Rahul Verma", "email": "rahul.verma@work.com"},
            {"name": "Rahul Office", "email": "rahul@office.in"}])):
        listener._handle_result(executor.send_email_action("Rahul", "", "see you at 5"))
    assert listener._panel.last["to"] == "rahul.verma@work.com"
    assert listener.spoken[-1] == ("Here's your draft to Rahul Verma (I also found Rahul Office - change it "
                                   "if needed). Say send, or tell me what to change.")


def test_email_myself(listener):
    listener._panel = FakePanel()
    with mock.patch.object(executor.requests, "post", side_effect=_resolver(
            [{"name": "you", "email": "me@example.com", "self": True}])):
        listener._handle_result(executor.send_email_action("myself", "", "buy milk"))
    assert listener._panel.last["to"] == "me@example.com"
    assert listener.spoken[-1].startswith("Here's your draft to yourself.")


def test_brain_down_falls_back_to_bad_address_card(listener):
    listener._panel = FakePanel()
    listener._handle_result(executor.send_email_action("Priya", "", "hi"))   # network blocked
    assert listener._panel.last["to"] == "Priya"
    assert "doesn't look right" in listener.spoken[-1]
