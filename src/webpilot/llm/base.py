"""The LLM interface every adapter implements, plus prices for cost tracking."""

from __future__ import annotations

from typing import Any, Protocol


class LLMError(RuntimeError):
    """A provider call failed after the adapter's own retries."""


class LLM(Protocol):
    """One request = one system prompt + one user turn + the tool list -> at most one tool call.

    The agent sends a fresh, self-contained request every step (task, progress so far and the
    current page), so adapters never have to replay or edit conversation history.
    """

    model: str

    def complete(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> "LLMResponse":  # noqa: F821
        ...


# USD per million tokens: (input, output, cache read, cache write). Anthropic first-party prices as
# listed in Nov 2026; check the provider's pricing page before relying on them. Unknown models
# report cost as None unless you pass prices on the command line.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-fable-5-2": (8.00, 40.00, 0.20, 10.00),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0,
             prices: tuple[float, float, float, float] | None = None) -> float | None:
    p = prices or PRICES.get(model)
    if p is None:
        return None
    return (input_tokens * p[0] + output_tokens * p[1] + cache_read * p[2] + cache_write * p[3]) / 1_000_000


def text_blocks(user: list[dict[str, Any]]) -> str:
    """Join the text parts of a user turn (used by adapters that need plain text)."""
    return "\n".join(b["text"] for b in user if b.get("type") == "text")
