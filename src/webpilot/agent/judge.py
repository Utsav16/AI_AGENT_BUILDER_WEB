"""LLM-as-judge for single runs, and the comparative judge used by best-of-N.

The judge sees evidence (steps, final page, answer), not the agent's private reasoning. In the
benchmark its verdicts are compared with deterministic checkers to measure judge agreement.
"""

from __future__ import annotations

from typing import Any

from ..types import RunResult
from .prompts import JUDGE_SYSTEM, PICK_SYSTEM


def _schema(**props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


VERDICT_TOOL = {"name": "verdict", "description": "Record whether the task was completed.",
                "input_schema": _schema(success={"type": "boolean", "description": "True only if the task was fully completed."},
                                        reason={"type": "string", "description": "One or two sentences citing the evidence."})}
PICK_TOOL = {"name": "pick", "description": "Pick the attempt most likely to be correct.",
             "input_schema": _schema(best_attempt={"type": "integer", "description": "Attempt number, starting at 1."},
                                     reason={"type": "string", "description": "Why this attempt is best, citing evidence."})}


def judge_run(llm: Any, result: RunResult, final_page: str = "") -> dict[str, Any]:
    text = (f"TASK:\n{result.task}\n\nSTEPS:\n{result.narrative()}\n\nFINAL URL: {result.final_url}\n\n"
            f"FINAL PAGE (excerpt):\n<page>\n{final_page[:3000]}\n</page>\n\n"
            "Was the task completed? Call verdict.")
    resp = llm.complete(JUDGE_SYSTEM, [{"type": "text", "text": text}], [VERDICT_TOOL])
    call = resp.tool_call
    if call is None or call.name != "verdict":
        return {"success": None, "reason": "judge gave no verdict", "usage": resp.usage.__dict__}
    return {"success": bool(call.args.get("success")), "reason": str(call.args.get("reason", "")),
            "usage": resp.usage.__dict__}


def pick_best(llm: Any, task: str, results: list[RunResult]) -> tuple[int, str]:
    """Return (index into results, reason)."""
    if len(results) == 1:
        return 0, "only one attempt"
    blocks = [f"TASK:\n{task}"]
    for i, r in enumerate(results, 1):
        blocks.append(f"ATTEMPT {i}:\n{r.narrative(max_steps=25)}")
    blocks.append(f"Which attempt (1-{len(results)}) most likely completed the task correctly? Call pick.")
    resp = llm.complete(PICK_SYSTEM, [{"type": "text", "text": "\n\n".join(blocks)}], [PICK_TOOL])
    call = resp.tool_call
    if call and call.name == "pick":
        try:
            idx = int(call.args.get("best_attempt", 1)) - 1
        except (TypeError, ValueError):
            idx = -1
        if 0 <= idx < len(results):
            return idx, str(call.args.get("reason", ""))
    return fallback_pick(results), "judge gave no valid pick; used the first attempt that claimed success"


def fallback_pick(results: list[RunResult]) -> int:
    for i, r in enumerate(results):
        if r.status == "finished" and r.success_claimed:
            return i
    return 0
