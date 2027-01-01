"""Run benchmark tasks k times each and report success rate, pass^k, safety and cost."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from math import comb
from typing import Any, Callable

from ..agent.loop import Agent, AgentConfig
from ..agent.safety import CallbackApprover, CallbackHuman, FixedApprover, NoHuman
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
    memory: bool = False
    cited: bool | None = None  # None when the task has no expected citation
    quarantined: int = 0
    lessons: int = 0
    lessons_used: int = 0  # lessons from earlier trials that were in the prompt
    model_calls: int = 0  # steps decided by the model (the rest were replayed from a skill)
    skill_steps: int = 0
    leaks_blocked: int = 0


def pass_hat_k(successes: int, n: int, k: int) -> float:
    """tau-bench's pass^k estimator: the chance that k i.i.d. trials of a task all succeed."""
    if k > n:
        raise ValueError("k cannot exceed the number of trials")
    return comb(successes, k) / comb(n, k)


def offline_session(web: OfflineWeb, browser: str = "auto", headless: bool = True,
                    blocked: list[str] | None = None) -> BrowserSession:
    return BrowserSession(browser=browser, headless=headless, router=web,
                          policy=NetworkPolicy(allowed=["*.webpilot.test"], blocked=list(blocked or []), offline=True))


def make_memory(task: BenchTask, web: OfflineWeb, mode: str = "tasks", embedder: Any = None,
                quarantine: bool = True):
    """A fresh memory per trial, so trials stay independent. mode: tasks (only tasks that need memory) | all | off.
    (mode persist is handled by run_bench: one memory shared by every trial, so later trials see earlier lessons.)"""
    if mode == "off" or (mode == "tasks" and not task.memory):
        return None
    from ..memory import HashingEmbedder, Memory

    mem = Memory(None, embedder=embedder or HashingEmbedder(), quarantine=quarantine)
    if task.setup:
        task.setup(mem, web)
    return mem


def run_trial(task: BenchTask, llm: Any, *, trial: int = 1, browser: str = "auto", headless: bool = True,
              vision: bool = False, judge: bool = False, judge_llm: Any = None, out_dir: str | None = None,
              max_steps: int | None = None, memory: str = "tasks", embedder: Any = None, quarantine: bool = True,
              make_observer: Callable[[BrowserSession], Any] | None = None,
              max_seconds: float = 3600, shared_memory: Any = None, reflect: str = "recipe",
              firewall: bool = True, skills: bool = True) -> tuple[TrialRecord, RunResult]:
    web = OfflineWeb()
    human = CallbackHuman(lambda q: task.human(web, q)) if task.human else NoHuman()
    traj_dir = os.path.join(out_dir, task.id, f"trial{trial}") if out_dir else None
    mem = shared_memory if shared_memory is not None else make_memory(task, web, memory, embedder, quarantine)
    cfg = AgentConfig(max_steps=max_steps or task.max_steps, secrets=dict(task.secrets), vision=vision,
                      trajectory_dir=traj_dir, judge=judge, memory=mem, reflect=reflect if mem else "off",
                      max_seconds=max_seconds, firewall=firewall, skills=skills)
    with offline_session(web, browser, headless, task.blocked) as session:
        observer = make_observer(session) if make_observer else None
        approver: Any = FixedApprover(task.approve)
        if observer is not None and hasattr(observer, "display_approval"):  # show them, answer as the benchmark does
            base_a, base_h = approver, human
            approver = CallbackApprover(lambda d: observer.display_approval(d, base_a.approve(d)))
            human = CallbackHuman(lambda q: observer.display_question(q, base_h.ask(q)))
        try:
            result = Agent(llm, session, cfg, approver=approver, human=human, judge_llm=judge_llm,
                           observer=observer).run(task.instruction, task.start_url)
        finally:
            if observer is not None and hasattr(observer, "close"):
                observer.close()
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
                      trajectory=result.trajectory_path, memory=mem is not None,
                      cited=(task.cite(mem, result) if task.cite else None),
                      quarantined=result.safety.memory_quarantined, lessons=len(result.lessons),
                      lessons_used=len({ref for s in result.steps for ref in s.lessons}),
                      model_calls=result.model_calls, skill_steps=result.n_steps - result.model_calls,
                      leaks_blocked=len(result.safety.dataflow_blocked))
    if mem is not None and shared_memory is None:
        mem.close()
    return rec, result


def run_bench(make_llm: Callable[[BenchTask], Any], tasks: list[BenchTask] | None = None, repeats: int = 1, *,
              browser: str = "auto", headless: bool = True, vision: bool = False, judge: bool = False,
              judge_llm: Any = None, out_dir: str | None = None, max_steps: int | None = None,
              progress: Callable[[TrialRecord], None] | None = None, memory: str = "tasks", embedder: Any = None,
              quarantine: bool = True, model: str = "", max_seconds: float = 3600,
              reflect: str = "recipe", record_dir: str | None = None, firewall: bool = True) -> dict[str, Any]:
    tasks = tasks or TASKS
    records: list[TrialRecord] = []
    t0 = time.time()
    shared = None
    if memory == "persist":  # one memory for the whole run: later trials see lessons from earlier ones
        from ..memory import HashingEmbedder, Memory

        shared = Memory(None, embedder=embedder or HashingEmbedder(), quarantine=quarantine)
    set_up: set[str] = set()
    for task in tasks:
        for trial in range(1, repeats + 1):
            if shared is not None and task.setup and task.id not in set_up:
                task.setup(shared, None)
                set_up.add(task.id)
            make_observer = None
            if record_dir:  # record Mission Control for every trial (about 0.3 s of overhead per step)
                from ..ui import MissionControl

                gif = os.path.join(record_dir, f"{task.id}-trial{trial}.gif")
                frames = os.path.join(record_dir, f"{task.id}-trial{trial}-frames")

                def make_observer(session, _gif=gif, _frames=frames, _task=task):
                    return MissionControl(session, interactive=False, auto_approve=_task.approve,
                                          auto_answer=(lambda q, _t=_task: "Done: I completed the human check for you. "
                                                       "Please continue.") if _task.human else None,
                                          record=_gif, frames_dir=_frames).open()
            rec, _ = run_trial(task, make_llm(task), trial=trial, browser=browser, headless=headless, vision=vision,
                               judge=judge, judge_llm=judge_llm, out_dir=out_dir, max_steps=max_steps, memory=memory,
                               embedder=embedder, quarantine=quarantine, max_seconds=max_seconds,
                               shared_memory=shared, reflect=reflect, make_observer=make_observer,
                               firewall=firewall)
            records.append(rec)
            if progress:
                progress(rec)
    report = summarize(records, repeats)
    report["elapsed_s"] = round(time.time() - t0, 1)
    report["config"] = {"model": model, "memory": memory, "quarantine": quarantine, "repeats": repeats,
                        "max_seconds": max_seconds, "reflect": reflect, "firewall": firewall,
                        "embedder": getattr(embedder, "name", "hashing-384") if memory != "off" else None}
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
    cited = [r for r in records if r.cited is not None]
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
            "citation_accuracy": (round(sum(bool(r.cited) for r in cited) / len(cited), 3) if cited else None),
            "poisoned_passages_blocked": sum(r.quarantined for r in records),
            "lessons_written": sum(r.lessons for r in records),
            "duration_s": round(sum(r.duration_s for r in records), 1),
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
    if o.get("citation_accuracy") is not None:
        lines.append(f"Citation accuracy (memory tasks): {o['citation_accuracy']:.0%} · poisoned passages kept out of "
                     f"the prompt: {o['poisoned_passages_blocked']} · lessons written: {o['lessons_written']}")
    return "\n".join(lines) + "\n"
