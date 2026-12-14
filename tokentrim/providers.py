"""Short names for common LLM providers, so `--upstream gemini` works instead of a full URL.

Any other provider works too: pass its base URL (without the trailing /v1), e.g.
`--upstream https://my-llm.example.com`. Point your agent's base URL at the proxy and keep
the same path suffix it normally uses (usually /v1 for OpenAI-compatible APIs).
"""
from __future__ import annotations

# name: (upstream URL, how to point an agent / SDK at the proxy)
PROVIDERS: "dict[str, tuple[str, str]]" = {
    "anthropic":  ("https://api.anthropic.com",                 "ANTHROPIC_BASE_URL=http://127.0.0.1:{port}"),
    "openai":     ("https://api.openai.com",                    "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
    "gemini":     ("https://generativelanguage.googleapis.com", "Gemini SDK base_url=http://127.0.0.1:{port}"),
    "openrouter": ("https://openrouter.ai/api",                 "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
    "groq":       ("https://api.groq.com/openai",               "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
    "deepseek":   ("https://api.deepseek.com",                  "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
    "mistral":    ("https://api.mistral.ai",                    "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
    "xai":        ("https://api.x.ai",                          "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
    "together":   ("https://api.together.xyz",                  "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
    "ollama":     ("http://127.0.0.1:11434",                    "OLLAMA_HOST=http://127.0.0.1:{port}  (or OPENAI_BASE_URL=.../v1)"),
    "lmstudio":   ("http://127.0.0.1:1234",                     "OPENAI_BASE_URL=http://127.0.0.1:{port}/v1"),
}


def resolve_upstream(value: str) -> str:
    """Provider name -> URL; URLs are returned unchanged. Raises ValueError for anything else."""
    name = value.strip().lower()
    if name in PROVIDERS:
        return PROVIDERS[name][0]
    if value.startswith(("http://", "https://")):
        return value.rstrip("/")
    raise ValueError(f"unknown provider {value!r}: use a URL or one of {', '.join(PROVIDERS)}")


def client_hint(value: str, port: int) -> "str | None":
    name = value.strip().lower()
    return PROVIDERS[name][1].format(port=port) if name in PROVIDERS else None
