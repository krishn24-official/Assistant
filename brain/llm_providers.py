"""
Unified interface over several LLM providers with automatic fallback. Each
provider takes the same input (system prompt, user text) and returns the same
output shape:

    {"action": "<tool_name>", "params": {...}, "provider_used": "<name>"}

If a provider fails for ANY reason (no key, rate limit, network down, timeout,
reply without a tool call, malformed JSON) the next one in
settings.provider_order is tried. The last one is a local model running on this
PC (llama.cpp), so commands keep working without internet.
"""
import json
import time
from typing import Any, Callable, Dict, Optional

import requests

from config import settings
from schemas import TOOLS_OPENAI_FORMAT, to_gemini_tools

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
MISTRAL_URL = "https://api.mistral.ai/v1/chat/completions"
GEMINI_URL_TMPL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# (connect, read) seconds: fail fast when offline, but give a slow model time to answer.
CLOUD_TIMEOUT = (4, 20)
KNOWN_ACTIONS = {t["function"]["name"] for t in TOOLS_OPENAI_FORMAT}
LOCAL_MAX_TOKENS_INTENT = 300     # a tool call (incl. an edited email body) fits easily
LOCAL_MAX_TOKENS_TEXT = 500       # spoken answers and drafted messages


class ProviderError(Exception):
    pass


def _post(url: str, name: str, timeout, **kwargs) -> Dict[str, Any]:
    """POST and return parsed JSON; every failure becomes ProviderError (audit H3)."""
    try:
        resp = requests.post(url, timeout=timeout, **kwargs)
    except requests.RequestException as e:
        # Don't include the URL or headers: they can contain API keys.
        raise ProviderError(f"{name} unreachable ({type(e).__name__})")
    if resp.status_code != 200:
        raise ProviderError(f"{name} {resp.status_code}: {resp.text[:200]}")
    try:
        return resp.json()
    except ValueError:
        raise ProviderError(f"{name} returned invalid JSON")


def _tool_call_from_openai(name: str, data: Dict[str, Any]) -> Dict[str, Any]:
    try:
        call = data["choices"][0]["message"]["tool_calls"][0]["function"]
        args = call.get("arguments") or "{}"
        params = json.loads(args) if isinstance(args, str) else args
    except (KeyError, IndexError, TypeError, ValueError):
        raise ProviderError(f"{name} replied without a valid tool call")
    if call.get("name") not in KNOWN_ACTIONS or not isinstance(params, dict):
        raise ProviderError(f"{name} called an unknown tool {call.get('name')!r}")
    return {"action": call["name"], "params": params}


def _openai_compatible(name, url, key, model, system_prompt, user_text, *, tools, tool_choice, timeout,
                       max_tokens=None):
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system_prompt},
                     {"role": "user", "content": user_text}],
    }
    if max_tokens:
        # Small local models can loop on nonsense input until the context is full;
        # a tool call needs well under 300 tokens.
        body["max_tokens"] = max_tokens
    if tools:
        body["tools"] = TOOLS_OPENAI_FORMAT
        body["tool_choice"] = tool_choice
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return _post(url, name, timeout, headers=headers, json=body)


# ---------------------------------------------------------------- intent (tool calling)

def _call_groq(system_prompt: str, user_text: str) -> Dict[str, Any]:
    if not settings.groq_api_key:
        raise ProviderError("no groq key configured")
    data = _openai_compatible("groq", GROQ_URL, settings.groq_api_key, settings.groq_model,
                              system_prompt, user_text, tools=True, tool_choice="required",
                              timeout=CLOUD_TIMEOUT)
    return _tool_call_from_openai("groq", data)


def _call_mistral(system_prompt: str, user_text: str) -> Dict[str, Any]:
    if not settings.mistral_api_key:
        raise ProviderError("no mistral key configured")
    data = _openai_compatible("mistral", MISTRAL_URL, settings.mistral_api_key, settings.mistral_model,
                              system_prompt, user_text, tools=True, tool_choice="any",
                              timeout=CLOUD_TIMEOUT)
    return _tool_call_from_openai("mistral", data)


def _call_local(system_prompt: str, user_text: str) -> Dict[str, Any]:
    data = _openai_compatible("local", settings.local_llm_url, "", "local", system_prompt, user_text,
                              tools=True, tool_choice="required",
                              timeout=(2, settings.local_llm_timeout), max_tokens=LOCAL_MAX_TOKENS_INTENT)
    return _tool_call_from_openai("local", data)


def _gemini_request(system_prompt: str, user_text: str, tools: bool) -> Dict[str, Any]:
    if not settings.gemini_api_key:
        raise ProviderError("no gemini key configured")
    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
    }
    if tools:
        body["tools"] = to_gemini_tools()
        body["tool_config"] = {"function_calling_config": {"mode": "ANY"}}
    # Key in a header, not the URL, so it never ends up in logs or tracebacks (audit H6).
    return _post(GEMINI_URL_TMPL.format(model=settings.gemini_model), "gemini", CLOUD_TIMEOUT,
                 headers={"x-goog-api-key": settings.gemini_api_key}, json=body)


def _call_gemini(system_prompt: str, user_text: str) -> Dict[str, Any]:
    data = _gemini_request(system_prompt, user_text, tools=True)
    try:
        part = data["candidates"][0]["content"]["parts"][0]["functionCall"]
        params = part.get("args", {}) or {}
    except (KeyError, IndexError, TypeError):
        raise ProviderError("gemini replied without a valid tool call")
    if part.get("name") not in KNOWN_ACTIONS:
        raise ProviderError(f"gemini called an unknown tool {part.get('name')!r}")
    return {"action": part["name"], "params": params}


_PROVIDER_FUNCS: Dict[str, Callable] = {
    "groq": _call_groq,
    "mistral": _call_mistral,
    "gemini": _call_gemini,
    "local": _call_local,
}

SYSTEM_PROMPT = (
    "You are a voice assistant intent parser. Given a spoken command, "
    "call exactly one of the available tools with the right arguments. "
    "Never respond with plain text - always use a tool call. "
    "answer_question is only for questions the USER asks you - never use it "
    "to ask the user for missing details; call the action with what you have instead. "
    "Never invent content the user did not say (names, messages, times). "
    "For greetings, thanks, compliments or other small talk, use answer_question so the "
    "user gets a friendly spoken reply. "
    "If the words make no sense as a request, use no_action."
)


# When a provider can't be reached (no internet), skip it for a while instead of
# waiting for it to fail again on every command. Measured offline: three cloud
# providers failing first added ~6 s to every command.
UNREACHABLE_SKIP_S = 30.0
_skip_until: Dict[str, float] = {}


def _try_providers(funcs: Dict[str, Callable], call: Callable[[Callable], Any], kind: str):
    errors, skipped = [], []
    for name in settings.provider_order:
        name = name.strip()
        fn = funcs.get(name)
        if not fn:
            continue
        if time.time() < _skip_until.get(name, 0):
            skipped.append(name)
            continue
        print(f"[provider] {kind}: trying {name}...")
        t0 = time.time()
        try:
            result = call(fn)
            print(f"[provider] {name} succeeded in {time.time() - t0:.2f}s")
            _skip_until.pop(name, None)
            return name, result
        except ProviderError as e:
            print(f"[provider] {name} FAILED in {time.time() - t0:.2f}s: {e}")
            errors.append(str(e))
            if "unreachable" in str(e):
                _skip_until[name] = time.time() + UNREACHABLE_SKIP_S
    if skipped:
        errors.append(f"skipped (unreachable recently): {', '.join(skipped)}")
    raise ProviderError(f"all providers failed: {errors}")


def parse_intent(user_text: str, extra_context: Optional[str] = None) -> Dict[str, Any]:
    """Try each configured provider in order until one returns a valid tool call."""
    system_prompt = SYSTEM_PROMPT
    if extra_context:
        system_prompt += f"\n\nAdditional context:\n{extra_context}"
    name, result = _try_providers(_PROVIDER_FUNCS, lambda fn: fn(system_prompt, user_text), "intent")
    result["provider_used"] = name
    return result


# ---------------------------------------------------------------- plain text generation

def _text_from_openai(name: str, data: Dict[str, Any]) -> str:
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ProviderError(f"{name} returned no text")
    if not text or not text.strip():
        raise ProviderError(f"{name} returned empty text")
    return text


def _generate_groq(system_prompt: str, user_text: str) -> str:
    if not settings.groq_api_key:
        raise ProviderError("no groq key configured")
    return _text_from_openai("groq", _openai_compatible(
        "groq", GROQ_URL, settings.groq_api_key, settings.groq_model, system_prompt, user_text,
        tools=False, tool_choice=None, timeout=CLOUD_TIMEOUT))


def _generate_mistral(system_prompt: str, user_text: str) -> str:
    if not settings.mistral_api_key:
        raise ProviderError("no mistral key configured")
    return _text_from_openai("mistral", _openai_compatible(
        "mistral", MISTRAL_URL, settings.mistral_api_key, settings.mistral_model, system_prompt, user_text,
        tools=False, tool_choice=None, timeout=CLOUD_TIMEOUT))


def _generate_local(system_prompt: str, user_text: str) -> str:
    return _text_from_openai("local", _openai_compatible(
        "local", settings.local_llm_url, "", "local", system_prompt, user_text,
        tools=False, tool_choice=None, timeout=(2, settings.local_llm_timeout),
        max_tokens=LOCAL_MAX_TOKENS_TEXT))


def _generate_gemini(system_prompt: str, user_text: str) -> str:
    data = _gemini_request(system_prompt, user_text, tools=False)
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise ProviderError("gemini returned no text")


_GENERATE_FUNCS: Dict[str, Callable] = {
    "groq": _generate_groq,
    "mistral": _generate_mistral,
    "gemini": _generate_gemini,
    "local": _generate_local,
}


def generate_text(system_prompt: str, user_text: str) -> str:
    """Plain (non-tool-calling) generation for drafting and answers; same fallback."""
    _, text = _try_providers(_GENERATE_FUNCS, lambda fn: fn(system_prompt, user_text), "text")
    return text
