from types import SimpleNamespace

import pytest

from webpilot.agent.tools import TOOLS

anthropic = pytest.importorskip("anthropic", reason="optional Claude extra not installed")


class _FakeMessages:
    def __init__(self, resp):
        self.resp, self.kwargs = resp, None

    def create(self, **kw):
        self.kwargs = kw
        return self.resp


def _fake_client(resp):
    msgs = _FakeMessages(resp)
    return SimpleNamespace(messages=msgs, beta=SimpleNamespace(messages=msgs)), msgs


def _resp(content, stop="tool_use", model="claude-opus-5-5"):
    usage = SimpleNamespace(input_tokens=1200, output_tokens=80, cache_read_input_tokens=1000, cache_creation_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop, usage=usage, model=model)


def test_anthropic_request_shape_and_parse():
    from webpilot.llm.anthropic_llm import AnthropicLLM

    resp = _resp([SimpleNamespace(type="thinking", thinking=""),
                  SimpleNamespace(type="tool_use", id="tu1", name="click", input={"element_id": 4, "note": "x"})])
    client, msgs = _fake_client(resp)
    llm = AnthropicLLM(client=client)
    out = llm.complete("SYS", [{"type": "text", "text": "page"}, {"type": "image", "media_type": "image/jpeg", "data": "QQ=="}], TOOLS)
    kw = msgs.kwargs
    assert kw["model"] == "claude-opus-5-5" and kw["max_tokens"] == 16000
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert all(t["strict"] is True for t in kw["tools"])
    assert kw["output_config"] == {"effort": "medium"}
    assert kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    assert "tool_choice" not in kw and "temperature" not in kw and "thinking" not in kw
    assert kw["messages"][0]["content"][1]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "QQ=="}
    assert out.tool_call.name == "click" and out.tool_call.args["element_id"] == 4
    assert out.usage.cache_read_tokens == 1000 and out.usage.cost_usd == pytest.approx((1200 * 4 + 80 * 20 + 1000 * 0.2) / 1e6)


def test_anthropic_refusal_and_no_fallback_models():
    from webpilot.llm.anthropic_llm import AnthropicLLM

    client, msgs = _fake_client(_resp([SimpleNamespace(type="text", text="")], stop="refusal"))
    out = AnthropicLLM(client=client).complete("s", [{"type": "text", "text": "t"}], TOOLS)
    assert out.refused and out.tool_call is None
    client2, msgs2 = _fake_client(_resp([], stop="end_turn", model="claude-haiku-5-5"))
    AnthropicLLM(model="claude-haiku-5-5", effort=None, client=client2).complete("s", [{"type": "text", "text": "t"}], TOOLS)
    assert "betas" not in msgs2.kwargs and "output_config" not in msgs2.kwargs


def test_real_sdk_request_through_mock_transport():
    """Drive the real SDK with a mock HTTP transport: checks the exact request it sends (no network)."""
    import json

    import httpx2

    from webpilot.llm.anthropic_llm import AnthropicLLM

    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["beta"] = request.headers.get("anthropic-beta", "")
        seen["body"] = json.loads(request.content)
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "tool_use", "id": "toolu_1", "name": "scroll", "input": {"direction": "down", "note": ""}}],
            "stop_reason": "tool_use", "stop_sequence": None,
            "usage": {"input_tokens": 900, "output_tokens": 40, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

    client = anthropic.Anthropic(api_key="test-key", max_retries=0,
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    out = AnthropicLLM(client=client).complete("SYS", [{"type": "text", "text": "page"}], TOOLS)
    body = seen["body"]
    assert seen["url"].startswith("https://api.anthropic.com/v1/messages")
    assert "server-side-fallback-2026-07-01" in seen["beta"]
    assert body["model"] == "claude-opus-5-5" and body["fallbacks"] == "default"
    assert body["output_config"] == {"effort": "medium"}
    assert all(t["strict"] is True and t["input_schema"]["additionalProperties"] is False for t in body["tools"])
    assert not ({"tool_choice", "temperature", "top_p", "top_k", "thinking"} & set(body))
    assert out.tool_call.name == "scroll" and out.tool_call.args == {"direction": "down", "note": ""}
    assert out.usage.input_tokens == 900 and out.usage.cost_usd == pytest.approx((900 * 4 + 40 * 20) / 1e6)
