"""Review M8: checking unread mail used to make 1 + 15 Gmail calls one after another,
every minute. Now: one list call, plus one batch request for messages not seen before."""
from unittest import mock

import pytest

import gmail_client


def _msg(sender, subject, snippet):
    return {"payload": {"headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]},
            "snippet": snippet}


MAIL = {
    "m1": _msg("Priya <priya@x.com>", "Lunch?", "Are you free"),
    "m2": _msg("Bank <no-reply@bank.com>", "Statement", "Your statement"),
    "m3": _msg("Rahul <rahul@x.com>", "Notes", "Here are the notes"),
}


class FakeBatch:
    def __init__(self, callback, fail=()):
        self.cb, self.ids, self.fail = callback, [], fail

    def add(self, request, request_id=None):
        self.ids.append(request_id)

    def execute(self):
        for mid in reversed(self.ids):                 # Gmail doesn't promise the order of replies
            if mid in self.fail:
                self.cb(mid, None, Exception("404"))
            else:
                self.cb(mid, MAIL[mid], None)


class FakeGmail:
    def __init__(self, unread, fail=()):
        self.unread, self.fail, self.batches = unread, fail, []
        self.svc = mock.Mock()
        msgs = self.svc.users.return_value.messages.return_value
        msgs.list.return_value.execute.side_effect = lambda: {"messages": [{"id": i} for i in self.unread]}
        # A get request is only ever added to a batch; a plain tuple has no .execute(),
        # so fetching messages one by one would fail the test.
        msgs.get.side_effect = lambda userId, id, format, metadataHeaders: (
            ("get", id) if format == "metadata" and metadataHeaders == gmail_client._UNREAD_HEADERS
            else pytest.fail("must read headers only"))
        self.svc.new_batch_http_request.side_effect = self._batch

    def _batch(self, callback):
        b = FakeBatch(callback, self.fail)
        self.batches.append(b)
        return b


@pytest.fixture(autouse=True)
def empty_cache():
    gmail_client._summary_cache.clear()
    yield
    gmail_client._summary_cache.clear()


def _list(fake):
    with mock.patch.object(gmail_client, "get_gmail_service", return_value=fake.svc):
        return gmail_client.list_unread()


def test_first_check_fetches_everything_in_one_batch_in_inbox_order():
    fake = FakeGmail(["m1", "m2", "m3"])
    emails = _list(fake)
    assert [e["id"] for e in emails] == ["m1", "m2", "m3"]           # newest first, as Gmail listed them
    assert emails[0] == {"id": "m1", "from": "Priya <priya@x.com>", "subject": "Lunch?", "snippet": "Are you free",
                         "thread_id": "", "message_id": "", "references": "", "reply_to": ""}
    assert len(fake.batches) == 1 and fake.batches[0].ids == ["m1", "m2", "m3"]


def test_repeat_check_with_nothing_new_makes_no_extra_calls():
    fake = FakeGmail(["m1", "m2"])
    _list(fake)
    assert [e["id"] for e in _list(fake)] == ["m1", "m2"]
    assert len(fake.batches) == 1                                     # only the list call the second time


def test_only_new_messages_are_fetched():
    fake = FakeGmail(["m1", "m2"])
    _list(fake)
    fake.unread = ["m3", "m1", "m2"]
    assert [e["id"] for e in _list(fake)] == ["m3", "m1", "m2"]
    assert fake.batches[1].ids == ["m3"]


def test_read_messages_leave_the_cache():
    fake = FakeGmail(["m1", "m2"])
    _list(fake)
    fake.unread = ["m2"]
    _list(fake)
    assert set(gmail_client._summary_cache) == {"m2"}


def test_one_unreadable_message_does_not_break_the_check_and_is_retried():
    fake = FakeGmail(["m1", "m2"], fail={"m2"})
    assert [e["id"] for e in _list(fake)] == ["m1"]
    fake.fail = ()
    assert [e["id"] for e in _list(fake)] == ["m1", "m2"]
    assert fake.batches[1].ids == ["m2"]


def test_no_unread_mail_makes_no_batch():
    fake = FakeGmail([])
    assert _list(fake) == []
    assert fake.batches == []
