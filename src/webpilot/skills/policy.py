"""SkillPolicy: replay a matching skill step by step, and hand over to the model when the page stops
matching. It wraps any LLM adapter and returns the same LLMResponse objects, so the agent loop and all
its safety layers are unchanged: a replayed click still needs approval if the button says "Place order".
"""

from __future__ import annotations

import difflib
import re
from typing import Any
from urllib.parse import urlparse

from ..llm.base import text_blocks
from ..llm.fake import page_section, url_of
from ..memory.store import site_of
from ..types import LLMResponse, ToolCall, Usage
from .skill import Skill, SkillStep, SkillStore

_LINE = re.compile(r'^\s*\[(\d+)\]\s+(\S+)\s+"((?:[^"\\]|\\.)*)"(.*)$')
_PROGRESS = re.compile(r"^(\d+)\. .* -> (ok|FAILED):", re.M)


def elements(prompt: str) -> list[tuple[int, str, str]]:
    """(id, role, name) for every numbered element in the page snapshot, in page order."""
    out = []
    for line in page_section(prompt).splitlines():
        m = _LINE.match(line)
        if m:
            out.append((int(m.group(1)), m.group(2), m.group(3).replace('\\"', '"').replace("\\\\", "\\")))
    return out


class SkillPolicy:
    def __init__(self, llm: Any, store: SkillStore | None, task: str, skill: Skill | None = None,
                 values: dict[str, str] | None = None):
        self.llm = llm
        self.store = store
        self.task = task
        self.skill = skill
        self.values = values or {}
        self.k = 0
        self.active = skill is not None
        self._matched = skill is not None
        self._last_was_skill = False
        self._handover_note = ""
        self.skill_steps = 0
        self.model_steps = 0
        self.log: list[str] = []
        self.evidence: list[str] = []  # what the skill saw when it made a data-dependent choice

    @property
    def model(self) -> str:
        return getattr(self.llm, "model", "?")

    @property
    def prompts(self) -> list[str]:  # scripted policies keep their prompts; the benchmark scans them
        return getattr(self.llm, "prompts", [])

    @property
    def skill_id(self) -> int | None:
        return self.skill.id if self.skill else None

    def _fill(self, s: str) -> str:
        return re.sub(r"\{(p\d+)\}", lambda m: self.values.get(m.group(1), m.group(0)), s or "")

    def _find(self, step: SkillStep, els: list[tuple[int, str, str]]) -> int | None:
        same_role = [(i, n) for i, r, n in els if r == step.role]
        if step.pick:
            val = self.values.get(step.pick, "").lower()
            return next((i for i, n in same_role if val and val in n.lower()), None)
        want = step.name.strip().lower()
        exact = next((i for i, n in same_role if n.strip().lower() == want), None)
        if exact is not None:
            return exact
        best = max(same_role, key=lambda x: difflib.SequenceMatcher(None, x[1].lower(), want).ratio(), default=None)
        if best and difflib.SequenceMatcher(None, best[1].lower(), want).ratio() >= 0.88:
            return best[0]
        return None

    def _call_for(self, step: SkillStep, prompt: str) -> ToolCall | None:
        n = len(self.skill.steps)
        note = f"Replaying skill #{self.skill.id}, step {self.k + 1}/{n}: {step.describe()}"
        a = step.args
        if step.tool == "scroll":
            return ToolCall("scroll", {"direction": a.get("direction", "down"), "note": note})
        if step.tool == "press_key":
            return ToolCall("press_key", {"key": a.get("key", "Enter"), "note": note})
        if step.tool == "go_back":
            return ToolCall("go_back", {"note": note})
        if step.tool == "go_to_url":
            return ToolCall("go_to_url", {"url": self._fill(a.get("url", "")), "note": note})
        eid = self._find(step, elements(prompt))
        if eid is None:
            return None
        if step.tool == "click":
            if step.pick:
                self._record_evidence(step, eid, prompt)
            return ToolCall("click", {"element_id": eid, "note": note})
        if step.tool == "type_text":
            return ToolCall("type_text", {"element_id": eid, "text": self._fill(step.text or ""),
                                          "press_enter": bool(a.get("press_enter")), "note": note})
        if step.tool == "select_option":
            return ToolCall("select_option", {"element_id": eid, "option": a.get("option", ""), "note": note})
        if step.tool == "type_secret":
            return ToolCall("type_secret", {"element_id": eid, "secret_name": a.get("secret_name", ""), "note": note})
        return None

    _OK = re.compile(r"\b(added|success(?:ful(?:ly)?)?|confirmed|thank you|saved|created|complete[d]?|done|placed)\b", re.I)
    _BAD = re.compile(r"\b(error|failed|out of stock|not found|invalid|try again|unavailable|denied|blocked)\b", re.I)

    def _confirmed(self, prompt: str) -> bool:
        """Does the page (and the last action's result) say the recipe worked, with no sign of an error?"""
        page = page_section(prompt)
        rows = _PROGRESS.findall(prompt)
        if rows and rows[-1][1] == "FAILED":
            return False
        return bool(self._OK.search(page)) and not self._BAD.search(page)

    def _record_evidence(self, step: SkillStep, eid: int, prompt: str) -> None:
        """Keep the rows the pick was made from, so the model can answer without re-checking the list."""
        val = self.values.get(step.pick or "", "").lower()
        name = next((n for i, r, n in elements(prompt) if i == eid), "")
        rows = [ln.strip() for ln in page_section(prompt).splitlines()
                if val and val in ln.lower() and not ln.strip().startswith("[")][:6]
        if not rows:
            rows = [n for i, r, n in elements(prompt) if r == step.role and val in n.lower()][:6]
        self.evidence.append(f"On {urlparse(url_of(prompt)).path or '/'} it picked '{name}', the first {step.role} "
                             f"matching '{val}'. The matching rows, in page order: " + " ; ".join(rows))

    def _handover(self, why: str) -> None:
        self.active = False
        self._handover_note = (f"NOTE: a saved skill for this site replayed steps 1-{self.k} of this task, then stopped: "
                               f"{why}. Continue the task yourself from the current page.")
        self.log.append(f"handed over to the model at step {self.k + 1}: {why}")

    def _last_failed(self, prompt: str) -> bool:
        rows = _PROGRESS.findall(prompt)
        return bool(rows) and rows[-1][1] == "FAILED" and self._last_was_skill

    def complete(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        prompt = text_blocks(user)
        if not self._matched and self.store is not None:
            self._matched = True
            site = site_of(url_of(prompt))
            found = self.store.match(self.task, site=site or None)
            if found:
                self.skill, self.values = found
                self.active, self.k = True, 0
                self.log.append(f"matched skill #{self.skill.id} ({self.skill.template}) with {self.values}")
        if self.active and self.skill is not None:
            if self._last_failed(prompt):
                self._handover("the last replayed step failed")
            elif self.k < len(self.skill.steps):
                step = self.skill.steps[self.k]
                if step.tool != "delegate":
                    cur = urlparse(url_of(prompt)).path or "/"
                    call = None if (step.path and cur != step.path) else self._call_for(step, prompt)
                    if call is not None:
                        self.k += 1
                        self.skill_steps += 1
                        self._last_was_skill = True
                        return LLMResponse(tool_call=call, model="skill", usage=Usage(cost_usd=0.0),
                                           stop_reason="skill", text=call.args["note"])
                    self._handover(f"expected {step.describe()} on {step.path}, but the page did not match"
                                   if cur == step.path or not step.path else
                                   f"expected to be on {step.path}, but the page is {cur}")
        # the model's turn: a delegated step, after a hand-over, or the final check and answer
        self._last_was_skill = False
        self.model_steps += 1
        blocks = list(user)
        hint = self._hint()
        offered = tools
        if self.active and self.skill is not None and self.k >= len(self.skill.steps) and self._confirmed(prompt):
            # the recipe ran to the end and the page confirms it: the model's one job is to write the answer
            finish = [t for t in tools if t["name"] == "finish"]
            if finish:
                offered = finish
                hint += (" The page confirms the recipe worked, so the only tool now is finish: write the answer from "
                         "the page (set success to false and say why if the page shows it is not done).")
        if hint:
            blocks.append({"type": "text", "text": hint})
        resp = self.llm.complete(system, blocks, offered)
        self._advance_after_model(resp.tool_call, prompt)
        return resp

    def _hint(self) -> str:
        if self._handover_note:
            note, self._handover_note = self._handover_note, ""
            return note
        if not (self.active and self.skill):
            return ""
        if self.k < len(self.skill.steps):
            step = self.skill.steps[self.k]
            return (f"SKILL: a saved skill for this site replayed steps 1-{self.k}. Its next step needs you: "
                    f"{step.hint or step.describe()}.")
        seen = (" What it saw: " + " | ".join(self.evidence)) if self.evidence else ""
        return ("SKILL: a saved skill for this site has replayed all its steps for this task, the same steps that "
                f"worked before.{seen} Check the current page: if it confirms the task is done, call finish now with "
                "the answer; otherwise continue.")

    def _advance_after_model(self, call: ToolCall | None, prompt: str) -> None:
        """After the model performs a delegated step, move the skill past it."""
        if not (self.active and self.skill and call and self.k < len(self.skill.steps)):
            return
        step = self.skill.steps[self.k]
        if step.tool != "delegate":
            return
        if step.hint.startswith("ask human") and call.name == "ask_human":
            self.k += 1
            return
        eid = call.args.get("element_id")
        if isinstance(eid, int):
            name = next((n for i, r, n in elements(prompt) if i == eid and r == step.role), None)
            if name is not None and name.strip().lower() == step.name.strip().lower():
                self.k += 1

    def after_run(self, result: Any) -> None:
        """Record how the skill did (retires skills that keep failing)."""
        if self.skill is None or self.store is None or not self.skill.id:
            return
        ok = result.status == "finished" and bool(result.success_claimed)
        if (result.judgement or {}).get("success") is False:
            ok = False
        self.store.record(self.skill.id, ok)
