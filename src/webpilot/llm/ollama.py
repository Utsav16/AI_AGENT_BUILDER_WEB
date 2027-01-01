"""Native Ollama adapter (/api/chat, /api/embed): local, free and private. Built and tuned for Qwen3.

Why the native API instead of Ollama's OpenAI-compatible endpoint:
- `options.num_ctx`: Ollama's default context window is far too small for an agent prompt plus
  12 tool schemas; the OpenAI-compatible endpoint cannot raise it per request.
- `think`: Qwen3 is a hybrid reasoning model. Thinking off is fast enough for browsing on a laptop;
  turn it on for hard tasks. Its reasoning comes back separately and is shown in Mission Control.
- `keep_alive`: keeps the model loaded between agent steps, so a step costs one forward pass and
  not a reload.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ..clock import awake_time
from ..types import LLMResponse, ToolCall, Usage
from .base import LLMError

# Qwen3-4B-Instruct-2507: the non-thinking 4B. (Ollama's plain `qwen3:4b` tag is now the Thinking-2507
# variant, which reasons for hundreds of tokens before every click: too slow for browsing on a CPU.)
DEFAULT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
DEFAULT_EMBED_MODEL = "qwen3-embedding:0.6b"
MAX_CTX = 32768
Transport = Callable[[str, str, dict | None, float], dict]  # (method, path, payload, timeout) -> json


def ollama_host(host: str | None = None) -> str:
    h = (host or os.environ.get("OLLAMA_HOST") or "127.0.0.1:11434").strip().rstrip("/")
    if not re.match(r"^https?://", h):
        h = "http://" + h
    return h.replace("://0.0.0.0", "://127.0.0.1")


def _http(host: str) -> Transport:
    def call(method: str, path: str, payload: dict | None, timeout: float) -> dict:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(host + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:400]
            if e.code == 404 and "not found" in body.lower():
                model = (payload or {}).get("model", "")
                raise LLMError(f"Ollama does not have model {model!r}. Run: ollama pull {model}") from None
            raise LLMError(f"Ollama HTTP {e.code}: {body}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise LLMError(f"Cannot reach Ollama at {host} ({e}). Start it with `ollama serve` "
                           "(or run `webpilot doctor`).") from None
    return call


_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S)
# Small models sometimes narrate an action in the agent's own result format instead of calling a tool
# ("[4] button "Add to cart" -> ok: Clicked [4] ..."). These patterns read the action they narrate.
_NARRATED = [
    (re.compile(r"\bClicked \[(\d+)\]"), lambda m: ("click", {"element_id": int(m.group(1))})),
    (re.compile(r"\bTyped '((?:[^'\\]|\\.)*)' into \[(\d+)\](?:\s+'[^']*')?( and pressed Enter)?"),
     lambda m: ("type_text", {"element_id": int(m.group(2)), "text": m.group(1), "press_enter": bool(m.group(3))})),
    (re.compile(r"\bSelected '((?:[^'\\]|\\.)*)' in \[(\d+)\]"),
     lambda m: ("select_option", {"element_id": int(m.group(2)), "option": m.group(1)})),
]


def narrated_action(content: str, tool_names: set[str]) -> ToolCall | None:
    """The action a reply narrates in the agent's own result format, if any (the first one only)."""
    best = None
    for rx, make in _NARRATED:
        m = rx.search(content or "")
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), make(m))
    if best is None or best[1][0] not in tool_names:
        return None
    name, args = best[1]
    args["note"] = "(read from a reply that described the action instead of calling the tool)"
    return ToolCall(name, args)


def tool_call_schema(tools: list[dict[str, Any]]) -> dict[str, Any]:
    """A JSON schema for one tool call; Ollama's `format` makes the model's output match it exactly."""
    return {"type": "object", "properties": {"name": {"type": "string", "enum": [t["name"] for t in tools]},
                                             "arguments": {"type": "object"}},
            "required": ["name", "arguments"]}


class OllamaLLM:
    def __init__(self, model: str = DEFAULT_MODEL, host: str | None = None, think: bool | str = False,
                 num_ctx: int = 12288, temperature: float = 0.2, keep_alive: str = "30m", timeout_s: float = 900,
                 vision: bool = False, transport: Transport | None = None, max_retries: int = 1,
                 constrained_retry: bool = True):
        self.model = model
        self.host = ollama_host(host)
        self.think = think
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.keep_alive = keep_alive
        self.timeout_s = timeout_s
        self.vision = vision
        self.max_retries = max_retries
        self.constrained_retry = constrained_retry
        self.warnings: list[str] = []
        self._t = transport or _http(self.host)

    def _fit_context(self, payload: dict[str, Any]) -> None:
        """Ollama silently drops the start of a prompt that does not fit num_ctx (the system prompt and tools
        first). Estimate the size and raise num_ctx before that can happen."""
        est = len(json.dumps(payload["messages"])) / 3.2 + len(json.dumps(payload.get("tools", []))) / 3.6 + 600
        while est > 0.92 * self.num_ctx and self.num_ctx < MAX_CTX:
            self.num_ctx = min(MAX_CTX, self.num_ctx + 4096)
            self.warnings.append(f"prompt of ~{int(est)} tokens: raised num_ctx to {self.num_ctx}")
        payload["options"]["num_ctx"] = self.num_ctx

    def build_payload(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        text = "\n".join(b["text"] for b in user if b.get("type") == "text")
        msg: dict[str, Any] = {"role": "user", "content": text}
        images = [b["data"] for b in user if b.get("type") == "image"]
        if images and self.vision:
            msg["images"] = images
        return {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, msg],
            "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["input_schema"]}} for t in tools],
            "stream": False,
            "think": self.think,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.num_ctx, "temperature": self.temperature},
        }

    @staticmethod
    def parse(data: dict[str, Any], tool_names: set[str]) -> tuple[ToolCall | None, str, str]:
        msg = data.get("message") or {}
        content = msg.get("content") or ""
        thinking = msg.get("thinking") or ""
        inline = _THINK_BLOCK.findall(content)  # some templates leave <think> blocks in the content
        if inline:
            thinking = thinking or "\n".join(s[7:-8] for s in inline)
            content = _THINK_BLOCK.sub("", content).strip()
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    return ToolCall("__invalid__", {"error": f"arguments were not valid JSON: {args[:200]}"}), content, thinking
            return ToolCall(fn.get("name", ""), dict(args)), content, thinking
        from .openai_compat import extract_json_tool_call  # small models sometimes answer with JSON text

        return (extract_json_tool_call(content, tool_names) or narrated_action(content, tool_names)), content, thinking

    def complete(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        payload = self.build_payload(system, user, tools)
        self._fit_context(payload)
        t0 = awake_time()
        for attempt in range(self.max_retries + 1):
            try:
                data = self._t("POST", "/api/chat", payload, self.timeout_s)
                break
            except LLMError as e:
                if attempt >= self.max_retries or "does not have model" in str(e) or "Cannot reach" in str(e):
                    raise
                time.sleep(2)
        names = {t["name"] for t in tools}
        call, content, thinking = self.parse(data, names)
        retried = False
        if call is None and tools and self.constrained_retry:
            # one retry under constrained decoding: the output can only be a valid {name, arguments} object
            retry = dict(payload)
            retry.pop("tools", None)
            retry["format"] = tool_call_schema(tools)
            retry["messages"] = payload["messages"] + [
                {"role": "assistant", "content": content[:400] or "(no tool call)"},
                {"role": "user", "content": "That was not a tool call. Reply with only the JSON for the one tool call "
                                            "to make now: {\"name\": <tool>, \"arguments\": {...}}. Tools: " +
                                            "; ".join(f"{t['name']}({', '.join(k for k in t['input_schema']['properties'])})"
                                                      for t in tools)}]
            try:
                data2 = self._t("POST", "/api/chat", retry, self.timeout_s)
                call2, _, _ = self.parse(data2, names)
                if call2 is not None:
                    call, retried = call2, True
                    for k in ("prompt_eval_count", "eval_count", "prompt_eval_cached_count", "eval_duration"):
                        data[k] = int(data.get(k) or 0) + int(data2.get(k) or 0)
            except LLMError:
                pass
        latency = awake_time() - t0
        usage = Usage(input_tokens=int(data.get("prompt_eval_count") or 0), output_tokens=int(data.get("eval_count") or 0),
                      cache_read_tokens=int(data.get("prompt_eval_cached_count") or 0), cost_usd=0.0)
        eval_s = (data.get("eval_duration") or 0) / 1e9
        if retried:
            self.warnings.append("a reply without a tool call was retried under constrained decoding")
        return LLMResponse(tool_call=call, text=content, usage=usage, stop_reason=str(data.get("done_reason", "")),
                           latency_s=latency, model=f"ollama:{self.model}", thinking=thinking,
                           tokens_per_s=round(usage.output_tokens / eval_s, 1) if eval_s else 0.0)


class OllamaEmbedder:
    """Dense embeddings from a local Ollama model (default Qwen3-Embedding 0.6B)."""

    def __init__(self, model: str = DEFAULT_EMBED_MODEL, host: str | None = None, transport: Transport | None = None,
                 timeout_s: float = 300, batch: int = 16):
        self.model = model
        self.host = ollama_host(host)
        self.timeout_s = timeout_s
        self.batch = batch
        self._t = transport or _http(self.host)

    @property
    def name(self) -> str:
        return f"ollama:{self.model}"

    QUERY_INSTRUCT = "Instruct: Given a question or task, retrieve passages that help answer or complete it\nQuery: "

    def embed_query(self, texts: list[str]) -> list[list[float]]:
        """Qwen3-Embedding is trained with an instruction on the query side (documents go in as they are)."""
        if "qwen3-embedding" in self.model:
            texts = [self.QUERY_INSTRUCT + t for t in texts]
        return self.embed(texts)

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            data = self._t("POST", "/api/embed", {"model": self.model, "input": texts[i:i + self.batch],
                                                  "truncate": True, "keep_alive": "30m"}, self.timeout_s)
            out.extend(data.get("embeddings") or [])
        if len(out) != len(texts):
            raise LLMError(f"Ollama returned {len(out)} embeddings for {len(texts)} texts")
        return out


def ollama_status(host: str | None = None, transport: Transport | None = None, timeout_s: float = 3) -> dict[str, Any]:
    """{'running': bool, 'version': str, 'models': [names]} without raising."""
    t = transport or _http(ollama_host(host))
    try:
        ver = t("GET", "/api/version", None, timeout_s).get("version", "?")
        models = [m.get("name", "") for m in t("GET", "/api/tags", None, timeout_s).get("models", [])]
        return {"running": True, "version": ver, "models": models, "host": ollama_host(host)}
    except Exception as e:
        return {"running": False, "error": str(e), "models": [], "host": ollama_host(host)}


def pull(model: str, host: str | None = None, progress: Callable[[str], None] = print) -> None:
    """Download a model through the Ollama server, printing progress."""
    h = ollama_host(host)
    req = urllib.request.Request(h + "/api/pull", data=json.dumps({"model": model, "stream": True}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    last = ""
    with urllib.request.urlopen(req, timeout=3600) as r:
        for line in r:
            if not line.strip():
                continue
            ev = json.loads(line)
            if ev.get("error"):
                raise LLMError(f"pull {model}: {ev['error']}")
            msg = ev.get("status", "")
            if ev.get("total"):
                msg += f" {100 * (ev.get('completed') or 0) / ev['total']:.0f}%"
            if msg != last:
                progress(f"{model}: {msg}")
                last = msg
