"""Provider fallback must survive ANY provider failure, so the local offline model
is actually reached when the internet is down (audit H3, H5, H6)."""
import importlib
from unittest import mock

import pytest
import requests

import config
import llm_providers as lp
from config import settings


def _ok(name="open_app", args='{"app_name": "chrome"}'):
    r = mock.Mock(status_code=200)
    r.json.return_value = {"choices": [{"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}]}
    return r


def _text(content):
    r = mock.Mock(status_code=200)
    r.json.return_value = {"choices": [{"message": {"content": content}}]}
    return r


@pytest.fixture(autouse=True)
def fresh_skip_state():
    lp._skip_until.clear()
    yield
    lp._skip_until.clear()


@pytest.fixture(autouse=True)
def keys():
    with mock.patch.object(settings, "groq_api_key", "g"), mock.patch.object(settings, "mistral_api_key", "m"), \
         mock.patch.object(settings, "gemini_api_key", "SECRET_GEMINI_KEY"), \
         mock.patch.object(settings, "provider_order", ["groq", "mistral", "local"]):
        yield


@pytest.mark.parametrize("failure", [
    requests.ConnectionError("no internet"),
    requests.Timeout("slow"),
    mock.Mock(status_code=429, text="rate limited"),
    _text("Sure! I'll open Chrome."),                       # answered in text, no tool call
    _ok(args="{not json"),                                  # broken arguments
    _ok(name="format_disk", args='{"drive": "C"}'),         # tool that doesn't exist
])
def test_any_failure_falls_through_to_next_provider(failure):
    effects = [failure, _ok()] if not isinstance(failure, Exception) else [failure, _ok()]
    with mock.patch("requests.post", side_effect=effects):
        result = lp.parse_intent("open chrome")
    assert result == {"action": "open_app", "params": {"app_name": "chrome"}, "provider_used": "mistral"}


def test_offline_reaches_local_model():
    """No internet: both cloud providers fail to connect; the local model answers."""
    calls = []

    def post(url, **kw):
        calls.append(url)
        if url.startswith("https://"):
            raise requests.ConnectionError("Failed to resolve host")
        return _ok("web_search", '{"query": "weather"}')

    with mock.patch("requests.post", side_effect=post):
        result = lp.parse_intent("search the weather")
    assert result["provider_used"] == "local" and result["action"] == "web_search"
    assert calls[-1] == settings.local_llm_url


def test_unreachable_cloud_is_skipped_for_a_while_then_retried():
    """Offline: after one network failure, go straight to the local model."""
    calls = []

    def post(url, **kw):
        calls.append(url)
        if url.startswith("https://"):
            raise requests.ConnectionError("no internet")
        return _ok()

    clock = [1000.0]
    with mock.patch("requests.post", side_effect=post), mock.patch.object(lp.time, "time", lambda: clock[0]):
        lp.parse_intent("open chrome")
        assert len(calls) == 3                         # groq, mistral failed; local answered
        calls.clear()
        clock[0] += 10
        lp.parse_intent("open chrome")
        assert calls == [settings.local_llm_url]       # cloud skipped: straight to local
        calls.clear()
        clock[0] += lp.UNREACHABLE_SKIP_S
        lp.parse_intent("open chrome")
        assert len(calls) == 3                         # cloud retried after the pause


def test_rate_limit_is_not_skipped():
    """A 429 is not 'offline' - try that provider again next time."""
    with mock.patch("requests.post", side_effect=[mock.Mock(status_code=429, text="x"), _ok(), _ok()]) as post:
        lp.parse_intent("a")
        lp.parse_intent("b")
    assert post.call_args_list[2].args[0] == lp.GROQ_URL


def test_all_failing_raises_provider_error():
    with mock.patch("requests.post", side_effect=requests.ConnectionError("down")):
        with pytest.raises(lp.ProviderError, match="all providers failed"):
            lp.parse_intent("x")


def test_cloud_connect_timeout_is_short():
    with mock.patch("requests.post", return_value=_ok()) as post:
        lp.parse_intent("open chrome")
    connect, read = post.call_args.kwargs["timeout"]
    assert connect <= 5 and read >= 15


def test_gemini_key_never_in_url_or_error():
    with mock.patch.object(settings, "provider_order", ["gemini"]), \
         mock.patch("requests.post", side_effect=requests.ConnectionError(
             "HTTPSConnectionPool(host='x', port=443): Max retries exceeded with url: /v1beta?key=SECRET")) as post:
        with pytest.raises(lp.ProviderError) as e:
            lp.parse_intent("x")
    url = post.call_args.args[0]
    assert "SECRET" not in url and "key=" not in url
    assert post.call_args.kwargs["headers"]["x-goog-api-key"] == "SECRET_GEMINI_KEY"
    assert "SECRET" not in str(e.value)


def test_generate_text_falls_back_on_empty_and_network_errors():
    with mock.patch("requests.post", side_effect=[requests.ConnectionError("x"), _text("  "), _text("Paris.")]):
        assert lp.generate_text("s", "capital of France?") == "Paris."


def test_local_is_appended_to_any_provider_order(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER_ORDER", "groq, gemini")
    assert importlib.reload(config).Settings().provider_order == ["groq", "gemini", "local"]
    monkeypatch.setenv("LLM_PROVIDER_ORDER", "local,groq")
    assert importlib.reload(config).Settings().provider_order == ["local", "groq"]
    importlib.reload(config)


def test_local_provider_sends_tools_without_auth_header():
    with mock.patch.object(settings, "provider_order", ["local"]), \
         mock.patch("requests.post", return_value=_ok()) as post:
        lp.parse_intent("open chrome")
    kw = post.call_args.kwargs
    assert kw["json"]["tools"] and kw["json"]["tool_choice"] == "required"
    assert "Authorization" not in kw["headers"]
