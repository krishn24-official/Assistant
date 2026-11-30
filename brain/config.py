"""
Central config for the brain service.

All keys are optional - the app only uses providers that have a key set.
Get free-tier keys from:
  Groq:      https://console.groq.com          (fast, generous free tier)
  Mistral:   https://console.mistral.ai         (free tier w/ rate limits)
  Anthropic: https://console.anthropic.com      (small free credit for new accounts)
"""
import os
from dataclasses import dataclass, field
from typing import List

from dotenv import load_dotenv

from pathlib import Path
load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _provider_order() -> List[str]:
    order = [p.strip() for p in os.getenv("LLM_PROVIDER_ORDER", "groq,gemini,mistral").split(",") if p.strip()]
    if "local" not in order:
        order.append("local")
    return order


@dataclass
class Settings:
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    mistral_api_key: str = os.getenv("MISTRAL_API_KEY", "")
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    youtube_api_key: str = os.getenv("YOUTUBE_API_KEY", "")

    # Order to try providers in. First one with a key + no error wins.
    # Reorder in .env via LLM_PROVIDER_ORDER="groq,gemini,mistral". The offline "local"
    # model (llama.cpp, see tools/local_llm.py) is always tried last unless listed explicitly.
    provider_order: List[str] = field(default_factory=lambda: _provider_order())

    # Local model served by llama.cpp's llama-server (OpenAI-compatible API).
    local_llm_url: str = os.getenv("LOCAL_LLM_URL", "http://127.0.0.1:8090/v1/chat/completions")
    local_llm_timeout: float = float(os.getenv("LOCAL_LLM_TIMEOUT", "60"))

    groq_model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    mistral_model: str = os.getenv("MISTRAL_MODEL", "mistral-large-latest")
    anthropic_model: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")

    db_path: str = os.getenv("DB_PATH", "assistant_memory.db")
    host: str = os.getenv("HOST", "127.0.0.1")
    port: int = int(os.getenv("PORT", "8008"))

    # Shared secret for every API request (header X-Assistant-Token).
    # Empty = only requests from this PC (loopback) are accepted.
    # Set it before exposing the brain to the LAN (e.g. for the Android app).
    api_token: str = os.getenv("ASSISTANT_TOKEN", "")


settings = Settings()
