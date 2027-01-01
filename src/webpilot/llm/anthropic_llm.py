"""Adapter for Claude through the official Anthropic Python SDK (`pip install "webpilot[anthropic]"`).

Credentials: the zero-argument client picks up `ant auth login` or ANTHROPIC_API_KEY.

Notes for current models (Claude Opus 5.5 and newer):
- no forced tool_choice (it returns a 400), so the prompt asks for exactly one tool call and every
  tool schema is `strict` to keep arguments valid;
- no sampling parameters; thinking is adaptive by default; depth is set with `output_config.effort`;
- server-side refusal fallbacks are turned on for the models that support them.
"""

from __future__ import annotations

import time
from typing import Any

from ..clock import awake_time
from ..types import LLMResponse, ToolCall, Usage
from .base import LLMError, cost_usd

DEFAULT_MODEL = "claude-opus-5-5"
# Models that accept the server-side `fallbacks` parameter (beta server-side-fallback-2026-07-01).
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicLLM:
    def __init__(self, model: str = DEFAULT_MODEL, effort: str | None = "medium", max_tokens: int = 16000,
                 timeout_s: float = 120.0, max_retries: int = 2, prices: tuple | None = None,
                 fallbacks: bool = True, client: Any = None):
        try:
            import anthropic  # noqa: F401
        except ImportError as e:  # pragma: no cover - exercised only without the extra installed
            raise LLMError('Claude support needs the SDK: pip install "webpilot[anthropic]"') from e
        import anthropic

        self._anthropic = anthropic
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.prices = prices
        self.fallbacks = fallbacks and model in FALLBACK_MODELS
        self.client = client or anthropic.Anthropic(timeout=timeout_s, max_retries=max_retries)

    def _content(self, user: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for b in user:
            if b["type"] == "text":
                out.append({"type": "text", "text": b["text"]})
            elif b["type"] == "image":
                out.append({"type": "image", "source": {"type": "base64", "media_type": b["media_type"], "data": b["data"]}})
        return out

    def build_request(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        req: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            # The system prompt and tool list never change during a run, so they form a cacheable prefix.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "tools": [{"name": t["name"], "description": t["description"], "input_schema": t["input_schema"], "strict": True}
                      for t in tools],
            "messages": [{"role": "user", "content": self._content(user)}],
        }
        if self.effort:
            req["output_config"] = {"effort": self.effort}
        if self.fallbacks:
            req["betas"] = [FALLBACK_BETA]
            req["fallbacks"] = "default"
        return req

    def complete(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        a = self._anthropic
        req = self.build_request(system, user, tools)
        t0 = awake_time()
        try:
            if "betas" in req:
                resp = self.client.beta.messages.create(**req)
            else:
                resp = self.client.messages.create(**req)
        except a.BadRequestError as e:
            raise LLMError(f"bad request: {e.message}") from None
        except a.AuthenticationError:
            raise LLMError("authentication failed: run `ant auth login` or set ANTHROPIC_API_KEY") from None
        except a.PermissionDeniedError as e:
            raise LLMError(f"permission denied: {e.message}") from None
        except a.NotFoundError:
            raise LLMError(f"model or endpoint not found: {self.model}") from None
        except a.RateLimitError:
            raise LLMError("rate limited after retries; try again later") from None
        except a.APIStatusError as e:
            raise LLMError(f"API error {e.status_code}: {e.message}") from None
        except a.APIConnectionError:
            raise LLMError("network error talking to the Anthropic API") from None
        latency = awake_time() - t0
        return self.parse_response(resp, latency)

    def parse_response(self, resp: Any, latency: float = 0.0) -> LLMResponse:
        call: ToolCall | None = None
        texts: list[str] = []
        for block in resp.content:
            btype = getattr(block, "type", "")
            if btype == "tool_use" and call is None:
                call = ToolCall(name=block.name, args=dict(block.input or {}), id=block.id)
            elif btype == "text":
                texts.append(block.text)
            # thinking / fallback blocks carry nothing the agent needs
        u = resp.usage
        usage = Usage(
            input_tokens=int(getattr(u, "input_tokens", 0) or 0),
            output_tokens=int(getattr(u, "output_tokens", 0) or 0),
            cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
            cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
        )
        served_by = getattr(resp, "model", self.model) or self.model
        usage.cost_usd = cost_usd(served_by, usage.input_tokens, usage.output_tokens, usage.cache_read_tokens,
                                  usage.cache_write_tokens, prices=self.prices)
        refused = resp.stop_reason == "refusal"
        return LLMResponse(tool_call=None if refused else call, text="\n".join(texts), usage=usage,
                           stop_reason=resp.stop_reason or "", refused=refused, latency_s=latency, model=served_by)
