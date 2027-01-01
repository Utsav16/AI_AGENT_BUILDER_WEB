"""The native Ollama adapter, with a fake transport (no Ollama needed)."""

import json

import pytest

from webpilot.agent.tools import tools_for
from webpilot.llm import LLMError, resolve_auto
from webpilot.llm.ollama import OllamaEmbedder, OllamaLLM, ollama_host, ollama_status


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, path, payload, timeout):
        self.calls.append((method, path, payload))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r(payload) if callable(r) else r


def chat(tool_calls=None, content="", thinking="", **extra):
    msg = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    if thinking:
        msg["thinking"] = thinking
    return {"message": msg, "done_reason": "stop", "prompt_eval_count": 1200, "prompt_eval_cached_count": 900,
            "eval_count": 40, "eval_duration": 5_000_000_000, **extra}


def test_payload_uses_native_tools_think_and_context():
    t = FakeTransport(chat([{"function": {"name": "click", "arguments": {"element_id": 2, "note": "n"}}}]))
    llm = OllamaLLM("qwen3:4b-instruct-2507-q4_K_M", think=True, num_ctx=8192, transport=t)
    r = llm.complete("SYS", [{"type": "text", "text": "TASK"}, {"type": "image", "data": "abc"}], tools_for(True))
    method, path, p = t.calls[0]
    assert (method, path) == ("POST", "/api/chat")
    assert p["messages"] == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "TASK"}]  # no vision
    assert p["think"] is True and p["stream"] is False and p["keep_alive"] == "30m"
    assert p["options"]["num_ctx"] == 8192
    names = [x["function"]["name"] for x in p["tools"]]
    assert "recall" in names and names[-1] == "finish" and p["tools"][0]["type"] == "function"
    assert r.tool_call.name == "click" and r.tool_call.args["element_id"] == 2
    assert r.usage.input_tokens == 1200 and r.usage.cache_read_tokens == 900 and r.usage.cost_usd == 0.0
    assert r.tokens_per_s == 8.0 and r.model == "ollama:qwen3:4b-instruct-2507-q4_K_M"


def test_parse_variants():
    names = {"click", "finish"}
    call, _, _ = OllamaLLM.parse(chat([{"function": {"name": "click", "arguments": '{"element_id": 3}'}}]), names)
    assert call.args == {"element_id": 3}
    call, _, _ = OllamaLLM.parse(chat([{"function": {"name": "click", "arguments": "{oops"}}]), names)
    assert call.name == "__invalid__"
    call, content, thinking = OllamaLLM.parse(chat(content='<think>plan it</think>{"name": "finish", "arguments": '
                                                           '{"answer": "30", "success": true}}'), names)
    assert call.name == "finish" and thinking == "plan it" and "<think>" not in content
    call, _, thinking = OllamaLLM.parse(chat([{"function": {"name": "finish", "arguments": {}}}], thinking="t"), names)
    assert thinking == "t"


def test_context_is_raised_before_ollama_would_truncate():
    t = FakeTransport(lambda p: chat([{"function": {"name": "finish", "arguments": {}}}]))
    llm = OllamaLLM(num_ctx=4096, transport=t)
    llm.complete("S", [{"type": "text", "text": "x " * 9000}], tools_for(False))
    assert t.calls[0][2]["options"]["num_ctx"] > 4096 and llm.warnings


def test_errors_are_actionable():
    from webpilot.llm.ollama import _http

    with pytest.raises(LLMError, match="Cannot reach Ollama"):
        _http("http://127.0.0.1:9")("GET", "/api/version", None, 0.5)
    t = FakeTransport(LLMError("Ollama does not have model 'x'. Run: ollama pull x"))
    with pytest.raises(LLMError, match="ollama pull"):
        OllamaLLM("x", transport=t, max_retries=3).complete("s", [{"type": "text", "text": "t"}], [])
    assert len(t.calls) == 1  # no pointless retries for a missing model


def test_embedder_batches_and_instructs_queries():
    t = FakeTransport(lambda p: {"embeddings": [[1.0, 0.0]] * len(p["input"])},
                      lambda p: {"embeddings": [[1.0, 0.0]] * len(p["input"])},
                      lambda p: {"embeddings": [[0.0, 1.0]] * len(p["input"])})
    e = OllamaEmbedder(batch=2, transport=t)
    assert len(e.embed(["a", "b", "c"])) == 3 and [len(c[2]["input"]) for c in t.calls] == [2, 1]
    e.embed_query(["refund window"])
    assert t.calls[-1][2]["input"][0].startswith("Instruct: ") and e.name == "ollama:qwen3-embedding:0.6b"


def test_status_host_and_auto(monkeypatch):
    t = FakeTransport({"version": "0.40.26"}, {"models": [{"name": "qwen3:4b"}, {"name": "qwen3-embedding:0.6b"},
                                                          {"name": "qwen3:4b-instruct-2507-q4_K_M"}]})
    st = ollama_status(transport=t)
    assert st["running"] and st["version"] == "0.40.26" and len(st["models"]) == 3
    assert not ollama_status(transport=FakeTransport(LLMError("down")))["running"]
    assert ollama_host("0.0.0.0:11434") == "http://127.0.0.1:11434" and ollama_host("https://h:1/") == "https://h:1"
    import webpilot.llm.ollama as mod

    monkeypatch.setattr(mod, "ollama_status", lambda host=None, **k: st)
    assert resolve_auto() == "ollama:qwen3:4b-instruct-2507-q4_K_M"  # the fast non-thinking model first
    assert resolve_auto(think=True) == "ollama:qwen3:4b"
    monkeypatch.setattr(mod, "ollama_status", lambda host=None, **k: {"running": False, "models": []})
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(LLMError, match="ollama pull"):
        resolve_auto()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert resolve_auto().startswith("claude:")
    json.dumps(st)


def test_narrated_actions_are_read_and_constrained_retry_recovers():
    from webpilot.llm.ollama import narrated_action

    names = {t["name"] for t in tools_for(False)}
    c = narrated_action('[4] button "Add to cart" -> ok: Clicked [4] button "Add to cart". | note: next I will check', names)
    assert c.name == "click" and c.args["element_id"] == 4
    c = narrated_action("Typed 'water bottle' into [1] 'Search products' and pressed Enter.", names)
    assert c.name == "type_text" and c.args == {"element_id": 1, "text": "water bottle", "press_enter": True,
                                                "note": c.args["note"]}
    assert narrated_action("Selected 'Yearly' in [4] 'Billing'.", names).args["option"] == "Yearly"
    assert narrated_action("I think the task is done.", names) is None
    # a reply with no tool call at all: one retry under constrained decoding (format = the tool-call schema)
    t = FakeTransport(chat(content="Let me think about what to do next."),
                      {"message": {"content": '{"name": "finish", "arguments": {"answer": "done", "success": true}}'},
                       "eval_count": 12, "prompt_eval_count": 100})
    llm = OllamaLLM(transport=t)
    r = llm.complete("s", [{"type": "text", "text": "TASK"}], tools_for(False))
    assert r.tool_call.name == "finish" and len(t.calls) == 2
    retry = t.calls[1][2]
    assert "tools" not in retry and retry["format"]["properties"]["name"]["enum"][-1] == "finish"
    assert r.usage.output_tokens == 52 and llm.warnings
