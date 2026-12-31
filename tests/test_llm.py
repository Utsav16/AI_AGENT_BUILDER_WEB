import json

import pytest

from webpilot.agent.tools import TOOLS
from webpilot.llm import LLMError, make_llm
from webpilot.llm.base import cost_usd
from webpilot.llm.openai_compat import OpenAICompatLLM, extract_json_tool_call

NAMES = {t["name"] for t in TOOLS}


def test_openai_payload_and_parse_tool_call():
    llm = OpenAICompatLLM("qwen3:8b", base_url="http://localhost:11434/v1", api_key="ollama")
    payload = llm.build_payload("sys", [{"type": "text", "text": "hi"},
                                        {"type": "image", "media_type": "image/jpeg", "data": "AAA"}], TOOLS)
    assert payload["messages"][0] == {"role": "system", "content": "sys"}
    assert payload["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert payload["tools"][0]["type"] == "function" and payload["tool_choice"] == "auto"
    data = {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
        {"id": "c1", "function": {"name": "click", "arguments": json.dumps({"element_id": 3, "note": "n"})}}]}}]}
    call, _, finish = OpenAICompatLLM.parse_response(data, NAMES)
    assert call.name == "click" and call.args["element_id"] == 3 and finish == "tool_calls"


def test_openai_text_fallback_and_bad_json():
    text = 'I will click.\n```json\n{"name": "click", "arguments": {"element_id": 7, "note": ""}}\n```'
    assert extract_json_tool_call(text, NAMES).args["element_id"] == 7
    assert extract_json_tool_call('{"tool": "scroll", "args": {"direction": "down"}}', NAMES).name == "scroll"
    assert extract_json_tool_call("no call here", NAMES) is None
    bad = {"choices": [{"message": {"tool_calls": [{"function": {"name": "click", "arguments": "{oops"}}]}}]}
    call, _, _ = OpenAICompatLLM.parse_response(bad, NAMES)
    assert call.name == "__invalid__"


def test_make_llm_specs():
    from webpilot.llm.ollama import OllamaLLM

    o = make_llm("ollama:qwen3:8b", num_ctx=8192, think=True)
    assert isinstance(o, OllamaLLM) and o.model == "qwen3:8b" and o.host == "http://127.0.0.1:11434"
    assert o.num_ctx == 8192 and o.think is True
    c = make_llm("openai:gpt-x", base_url="http://localhost:9999/v1")
    assert isinstance(c, OpenAICompatLLM) and c.model == "gpt-x"
    with pytest.raises(LLMError):
        make_llm("nope:model")


def test_cost():
    assert cost_usd("claude-opus-5-5", 1_000_000, 100_000) == pytest.approx(4.0 + 2.0)
    assert cost_usd("unknown-model", 10, 10) is None
    assert cost_usd("x", 1_000_000, 0, prices=(1.0, 2.0, 0.1, 1.25)) == pytest.approx(1.0)
