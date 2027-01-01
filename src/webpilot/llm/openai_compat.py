"""Adapter for OpenAI-compatible chat-completions servers: Ollama, vLLM, LM Studio, OpenAI and others.

Standard library only (urllib), so the core install needs no SDK.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

from ..clock import awake_time
from ..types import LLMResponse, ToolCall, Usage
from .base import LLMError, cost_usd


class OpenAICompatLLM:
    def __init__(self, model: str, base_url: str | None = None, api_key: str | None = None,
                 timeout_s: float = 120.0, max_retries: int = 2, prices: tuple | None = None,
                 temperature: float | None = 0.0, vision: bool = True):
        self.model = model
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.prices = prices
        self.temperature = temperature
        self.vision = vision

    # -- request building ------------------------------------------------------------------
    def _user_content(self, user: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for b in user:
            if b["type"] == "text":
                out.append({"type": "text", "text": b["text"]})
            elif b["type"] == "image" and self.vision:
                out.append({"type": "image_url", "image_url": {"url": f"data:{b['media_type']};base64,{b['data']}"}})
        return out

    def build_payload(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": self._user_content(user)}],
            "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["input_schema"]}} for t in tools],
            "tool_choice": "auto",
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        return payload

    # -- response parsing ------------------------------------------------------------------
    @staticmethod
    def parse_response(data: dict[str, Any], tool_names: set[str]) -> tuple[ToolCall | None, str, str]:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        text = msg.get("content") or ""
        if isinstance(text, list):  # some servers return content parts
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            name = fn.get("name", "")
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except json.JSONDecodeError:
                return ToolCall(name="__invalid__", args={"error": f"arguments were not valid JSON: {raw[:200]}"}), text, choice.get("finish_reason", "")
            return ToolCall(name=name, args=args, id=tc.get("id", "")), text, choice.get("finish_reason", "")
        # Small local models often write the call as JSON in plain text instead of a tool call.
        call = extract_json_tool_call(text, tool_names)
        return call, text, choice.get("finish_reason", "")

    def complete(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        payload = self.build_payload(system, user, tools)
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        url = f"{self.base_url}/chat/completions"
        t0 = awake_time()
        last_err = ""
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                    data = json.loads(r.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:500]
                last_err = f"HTTP {e.code}: {detail}"
                if e.code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(2 ** attempt)
                    continue
                raise LLMError(f"{url} -> {last_err}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                last_err = str(e)
                if attempt < self.max_retries:
                    time.sleep(2 ** attempt)
                    continue
                raise LLMError(f"{url} -> {last_err}") from None
        latency = awake_time() - t0
        call, text, finish = self.parse_response(data, {t["name"] for t in tools})
        u = data.get("usage") or {}
        usage = Usage(input_tokens=int(u.get("prompt_tokens") or 0), output_tokens=int(u.get("completion_tokens") or 0))
        usage.cost_usd = cost_usd(self.model, usage.input_tokens, usage.output_tokens, prices=self.prices)
        return LLMResponse(tool_call=call, text=text, usage=usage, stop_reason=finish, latency_s=latency, model=self.model)


_JSON_OBJ = re.compile(r"\{.*\}", re.S)


def extract_json_tool_call(text: str, tool_names: set[str]) -> ToolCall | None:
    """Find a {"name": ..., "arguments": {...}} (or {"tool": ..., "args": ...}) object in free text."""
    if not text:
        return None
    candidates = [m.group(0) for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)]
    m = _JSON_OBJ.search(text)
    if m:
        candidates.append(m.group(0))
    for c in candidates:
        c = c.strip().strip("`")
        if c.startswith("json"):
            c = c[4:]
        try:
            obj = json.loads(c)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        name = obj.get("name") or obj.get("tool") or obj.get("function")
        args = obj.get("arguments", obj.get("args", obj.get("parameters", {})))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                continue
        if name in tool_names and isinstance(args, dict):
            return ToolCall(name=name, args=args)
    return None
