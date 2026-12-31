"""Pick an adapter from a model spec: `ollama:qwen3:4b`, `claude:claude-opus-5-5`, `openai:<model>` or `auto`."""

from __future__ import annotations

import os

from .base import LLM, LLMError, PRICES, cost_usd

__all__ = ["LLM", "LLMError", "PRICES", "cost_usd", "make_llm", "resolve_auto"]

# Fast non-thinking models first; the hybrid Qwen3 models (8b, 14b) can also think when --think is set.
RECOMMENDED_OLLAMA = ["qwen3:4b-instruct-2507-q4_K_M", "qwen3:4b-instruct", "qwen3:30b-a3b-instruct-2507-q4_K_M",
                      "qwen3:8b", "qwen3:14b", "qwen3:4b", "qwen3:1.7b"]
THINKING_OLLAMA = ["qwen3:8b", "qwen3:14b", "qwen3:4b-thinking-2507-q4_K_M", "qwen3:4b", "qwen3:30b", "qwen3:1.7b"]


def resolve_auto(think: bool | str = False, host: str | None = None) -> str:
    """auto = a local Qwen3 through Ollama if one is installed, else Claude if credentials exist."""
    from .ollama import ollama_status

    st = ollama_status(host)
    if st["running"]:
        have = set(st["models"])
        for m in (THINKING_OLLAMA if think else RECOMMENDED_OLLAMA):
            if m in have or f"{m}:latest" in have:
                return f"ollama:{m}"
        qwen = sorted(m for m in have if m.startswith("qwen3") and "embed" not in m)
        if qwen:
            return f"ollama:{qwen[0]}"
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "claude:claude-opus-5-5"
    raise LLMError("No model found. Install Ollama and run `ollama pull qwen3:4b` (free, local), "
                   "or set up Claude (`ant auth login`). `webpilot doctor` shows what is missing.")


def make_llm(spec: str, *, base_url: str | None = None, api_key: str | None = None, effort: str | None = "medium",
             prices: tuple | None = None, vision: bool = True, think: bool | str = False, num_ctx: int = 12288):
    """Create an adapter.

    - `ollama:<model>`, e.g. ollama:qwen3:4b — local Ollama (native API: tools, think, num_ctx)
    - `claude:<model>` (or `anthropic:`), e.g. claude:claude-opus-5-5 — official Anthropic SDK
    - `openai:<model>` — OpenAI or any compatible server (set --base-url / OPENAI_BASE_URL)
    - `auto` — a local Qwen3 if Ollama has one, else Claude
    """
    if spec == "auto":
        spec = resolve_auto(think, base_url)
    provider, _, model = spec.partition(":")
    provider = provider.lower()
    if provider == "ollama":
        from .ollama import DEFAULT_MODEL, OllamaLLM

        return OllamaLLM(model=model or DEFAULT_MODEL, host=base_url, think=think, num_ctx=num_ctx, vision=vision)
    if provider in ("claude", "anthropic"):
        from .anthropic_llm import DEFAULT_MODEL, AnthropicLLM

        return AnthropicLLM(model=model or DEFAULT_MODEL, effort=effort or None, prices=prices)
    if provider in ("openai", "compat"):
        from .openai_compat import OpenAICompatLLM

        return OpenAICompatLLM(model=model, base_url=base_url, api_key=api_key, prices=prices, vision=vision)
    raise LLMError(f"unknown model spec {spec!r}; use ollama:<model>, claude:<model>, openai:<model> or auto")
