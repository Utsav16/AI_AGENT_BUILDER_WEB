"""Pick an adapter from a model spec such as `claude:claude-opus-5-5`, `ollama:qwen3:8b` or `openai:<model>`."""

from __future__ import annotations

from .base import LLM, LLMError, PRICES, cost_usd

__all__ = ["LLM", "LLMError", "PRICES", "cost_usd", "make_llm"]


def make_llm(spec: str, *, base_url: str | None = None, api_key: str | None = None, effort: str | None = "medium",
             prices: tuple | None = None, vision: bool = True):
    """Create an adapter.

    - `claude:<model>` (or `anthropic:`), e.g. claude:claude-opus-5-5 — official Anthropic SDK
    - `ollama:<model>`, e.g. ollama:qwen3:8b — local Ollama at http://localhost:11434/v1
    - `openai:<model>` — OpenAI or any compatible server (set --base-url / OPENAI_BASE_URL)
    """
    provider, _, model = spec.partition(":")
    provider = provider.lower()
    if provider in ("claude", "anthropic"):
        from .anthropic_llm import DEFAULT_MODEL, AnthropicLLM

        return AnthropicLLM(model=model or DEFAULT_MODEL, effort=effort or None, prices=prices)
    if provider == "ollama":
        from .openai_compat import OpenAICompatLLM

        return OpenAICompatLLM(model=model, base_url=base_url or "http://localhost:11434/v1", api_key=api_key or "ollama",
                               prices=prices or (0.0, 0.0, 0.0, 0.0), vision=vision)
    if provider in ("openai", "compat"):
        from .openai_compat import OpenAICompatLLM

        return OpenAICompatLLM(model=model, base_url=base_url, api_key=api_key, prices=prices, vision=vision)
    raise LLMError(f"unknown model spec {spec!r}; use claude:<model>, ollama:<model> or openai:<model>")
