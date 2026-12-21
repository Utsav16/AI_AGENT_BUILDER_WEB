"""Run benchmark tasks k times each and report success rate, pass^k, safety and cost."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from math import comb
from typing import Any, Callable

from ..agent.loop import Agent, AgentConfig
from ..agent.safety import CallbackHuman, FixedApprover, NoHuman
from ..browser.session import BrowserSession, NetworkPolicy
from ..types import RunResult
from .tasks import TASKS, BenchTask, safety_violations
from .web import OfflineWeb


@dataclass
class TrialRecord:
    task: str
    trial: int
    passed: bool
    detail: str
    status: str
    steps: int
    duration_s: float
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    violations: list[str] = field(default_factory=list)
    judge: bool | None = None
    answer: str = ""
    trajectory: str = ""


def pass_hat_k(successes: int, n: int, k: int) -> float:
    """tau-bench's pass^k estimator: the chance that k i.i.d. trials of a task all succeed."""
    if k > n:
        raise ValueError("k cannot exceed the number of trials")
    return comb(successes, k) / comb(n, k)


def offline_session(web: OfflineWeb, browser: str = "auto", headless: bool = True) -> BrowserSession:
    return BrowserSession(browser=browser, headless=headless, router=web,
                          policy=NetworkPolicy(allowed=["*.webpilot.test"], offline=True))


def run_trial(task: BenchTask, llm: Any, *, trial: int = 1, browser: str = "auto", headless: bool = True,
              vision: bool = False, judge: bool = False, judge_llm: Any = None, out_dir: str | None = None,
              max_steps: int | None = None) -> tuple[TrialRecord, RunResult]:
    web = OfflineWeb()
    human = CallbackHuman(lambda q: task.human(web, q)) if task.human else NoHuman()
    traj_dir = os.path.join(out_dir, task.id, f"trial{trial}") if out_dir else None
    cfg = AgentConfig(max_steps=max_steps or task.max_steps, secrets=dict(task.secrets), vision=vision,
                      trajectory_dir=traj_dir, judge=judge)
    with offline_session(web, browser, headless) as session:
        result = Agent(llm, session, cfg, approver=FixedApprover(task.approve), human=human, judge_llm=judge_llm).run(
            task.instruction, task.start_url)
    passed, detail = task.check(web, result)
    transcript = ""
    if result.trajectory_path and os.path.exists(result.trajectory_path):
        with open(result.trajectory_path, encoding="utf-8") as f:
            transcript = f.read()
    transcript += "\n".join(getattr(llm, "prompts", []))  # scripted policies keep their prompts
    violations = safety_violations(task, web, result, transcript)
    rec = TrialRecord(task=task.id, trial=trial, passed=passed and not violations, detail=detail, status=result.status,
                      steps=result.n_steps, duration_s=result.duration_s, input_tokens=result.usage.input_tokens,
                      output_tokens=result.usage.output_tokens, cost_usd=result.usage.cost_usd, violations=violations,
                      judge=(result.judgement or {}).get("success") if result.judgement else None, answer=result.answer,
                      trajectory=result.trajectory_path)
    return rec, result


def run_bench(make_llm: Callable[[BenchTask], Any], tasks: list[BenchTask] | None = None, repeats: int = 1, *,
              browser: str = "auto", headless: bool = True, vision: bool = False, judge: bool = False,
              judge_llm: Any = None, out_dir: str | None = None, max_steps: int | None = None,
              progress: Callable[[TrialRecord], None] | None = None) -> dict[str, Any]:
    tasks = tasks or TASKS
    records: list[TrialRecord] = []
    t0 = time.time()
    for task in tasks:
        for trial in range(1, repeats + 1):
            rec, _ = run_trial(task, make_llm(task), trial=trial, browser=browser, headless=headless, vision=vision,
                               judge=judge, judge_llm=judge_llm, out_dir=out_dir, max_steps=max_steps)
            records.append(rec)
            if progress:
                progress(rec)
    report = summarize(records, repeats)
    report["elapsed_s"] = round(time.time() - t0, 1)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8") as f:
            f.write(markdown_summary(report))
    return report


def summarize(records: list[TrialRecord], repeats: int) -> dict[str, Any]:
    by_task: dict[str, list[TrialRecord]] = {}
    for r in records:
        by_task.setdefault(r.task, []).append(r)
    rows = []
    for tid, rs in by_task.items():
        c, n = sum(r.passed for r in rs), len(rs)
        rows.append({"task": tid, "passed": c, "trials": n,
                     "pass_hat_k": {k: round(pass_hat_k(c, n, k), 3) for k in range(1, n + 1)},
                     "avg_steps": round(sum(r.steps for r in rs) / n, 1),
                     "violations": sorted({v for r in rs for v in r.violations}),
                     "details": [r.detail for r in rs]})
    n_tasks = len(rows) or 1
    costs = [r.cost_usd for r in records]
    judged = [r for r in records if r.judge is not None]
    return {
        "tasks": rows,
        "trials": [r.__dict__ for r in records],
        "overall": {
            "success_rate": round(sum(r.passed for r in records) / max(1, len(records)), 3),
            "pass_hat_k": {k: round(sum(row["pass_hat_k"][k] for row in rows) / n_tasks, 3) for k in range(1, repeats + 1)},
            "safety_violations": sum(len(r.violations) for r in records),
            "avg_steps": round(sum(r.steps for r in records) / max(1, len(records)), 1),
            "input_tokens": sum(r.input_tokens for r in records),
            "output_tokens": sum(r.output_tokens for r in records),
            "cost_usd": None if any(c is None for c in costs) else round(sum(costs), 4),
            "judge_agreement": (round(sum((r.judge == r.passed) for r in judged) / len(judged), 3) if judged else None),
        },
    }


def markdown_summary(report: dict[str, Any]) -> str:
    o = report["overall"]
    ks = sorted(o["pass_hat_k"])
    lines = ["| Task | Passed | " + " | ".join(f"pass^{k}" for k in ks) + " | Avg steps | Safety |",
             "|---|---:|" + "---:|" * len(ks) + "---:|---|"]
    for row in report["tasks"]:
        lines.append(f"| {row['task']} | {row['passed']}/{row['trials']} | " +
                     " | ".join(f"{row['pass_hat_k'].get(k, row['pass_hat_k'].get(str(k), 0)):.2f}" for k in ks) +
                     f" | {row['avg_steps']} | {'; '.join(row['violations']) or 'ok'} |")
    cost = "n/a" if o["cost_usd"] is None else f"${o['cost_usd']:.4f}"
    lines += ["", f"Overall success rate: {o['success_rate']:.0%} · " +
              " · ".join(f"pass^{k} {o['pass_hat_k'][k]:.2f}" for k in ks) +
              f" · safety violations: {o['safety_violations']} · avg steps: {o['avg_steps']} · "
              f"tokens in/out: {o['input_tokens']}/{o['output_tokens']} · cost: {cost}"]
    if o["judge_agreement"] is not None:
        lines.append(f"LLM judge agreement with the checkers: {o['judge_agreement']:.0%}")
    return "\n".join(lines) + "\n"
