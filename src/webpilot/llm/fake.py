"""A scripted stand-in for an LLM, used by tests and by the benchmark's oracle policies.

A policy is a function that receives the user turn the agent sent (task, progress and the
current page snapshot as text) and returns the next ToolCall.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from ..types import LLMResponse, ToolCall, Usage
from .base import text_blocks

Policy = Callable[[str], ToolCall]


class ScriptedLLM:
    model = "scripted"

    def __init__(self, policy: Policy | list[ToolCall]):
        if isinstance(policy, list):
            calls = list(policy)
            self._policy: Policy = lambda _text: calls.pop(0) if calls else ToolCall("finish", {"answer": "", "success": False, "note": "script ended"})
        else:
            self._policy = policy
        self.prompts: list[str] = []

    def complete(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        text = text_blocks(user)
        self.prompts.append(text)
        call = self._policy(text)
        return LLMResponse(tool_call=call, usage=Usage(input_tokens=len(text) // 4, output_tokens=20, cost_usd=0.0),
                           stop_reason="tool_use", model=self.model)


# ---- helpers for writing policies against the snapshot text ---------------------------------

_LINE = re.compile(r"^\s*\[(\d+)\]\s+(\S+)\s+\"((?:[^\"\\]|\\.)*)\"(.*)$")


def page_section(prompt: str) -> str:
    m = re.search(r"<page\b[^>]*>(.*?)</page>", prompt, re.S)
    return m.group(1) if m else ""


def find(prompt: str, role: str | None = None, name: str | None = None, contains: str | None = None) -> int | None:
    """Return the element id of the first snapshot line matching role and name (regex, case-insensitive)."""
    for line in page_section(prompt).splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        eid, r, n, rest = int(m.group(1)), m.group(2), m.group(3), m.group(4)
        if role and r != role:
            continue
        if name and not re.search(name, n, re.I):
            continue
        if contains and contains.lower() not in (n + rest).lower():
            continue
        return eid
    return None


def url_of(prompt: str) -> str:
    m = re.search(r"<page\s+url=\"([^\"]*)\"", prompt)
    return m.group(1) if m else ""


def last_result(prompt: str) -> str:
    m = re.search(r"LAST ACTION RESULT:\n(.*?)\n(?:NOTICES:|CURRENT PAGE:)", prompt, re.S)
    return m.group(1).strip() if m else ""


def call(name: str, **args: Any) -> ToolCall:
    args.setdefault("note", "")
    return ToolCall(name, args)
