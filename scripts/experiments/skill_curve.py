"""Experiment: do compiled skills make repeat jobs faster with a real model?

Three shopping tasks on the offline shop, one after another, sharing one memory. With skills on, the
first run is compiled into a skill and the next two replay it; with --no-skills the same three tasks
run from scratch. Records time, model calls, replayed steps and success for each task.

    python scripts/experiments/skill_curve.py --model ollama:qwen3:4b-instruct-2507-q4_K_M --out runs/skills-on
    python scripts/experiments/skill_curve.py --model ... --no-skills --out runs/skills-off
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from webpilot.bench import run_trial  # noqa: E402
from webpilot.bench.tasks import SHOP, TASKS_BY_ID, BenchTask  # noqa: E402
from webpilot.demo import check_cheapest_bottle  # noqa: E402
from webpilot.llm import make_llm  # noqa: E402
from webpilot.memory import Memory, make_embedder  # noqa: E402


def check_keyboard(web, r):
    if web.state["shop"]["cart"] != {"p12": 1}:
        return False, f"cart should hold exactly 1 x Wireless Keyboard (p12), holds {web.state['shop']['cart']}"
    if "34.99" not in r.answer:
        return False, "answer should state the price $34.99"
    return True, "cheapest in-stock wireless keyboard in the cart and price reported"


TASKS = [
    TASKS_BY_ID["cheapest-mouse"],
    BenchTask("cheapest-bottle", "skill reuse", "Add the cheapest water bottle that is in stock to the cart, then tell "
              "me its name and price.", f"{SHOP}/index.html", check_cheapest_bottle),
    BenchTask("cheapest-keyboard", "skill reuse", "Add the cheapest wireless keyboard that is in stock to the cart, "
              "then tell me its name and price.", f"{SHOP}/index.html", check_keyboard),
]


def run_from_trajectory(path: str):
    """Rebuild a RunResult from a trajectory file (the learning run of an earlier experiment)."""
    from dataclasses import fields

    from webpilot.types import RunResult, SafetyEvents, StepRecord, Usage

    recs = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
    run = next(r for r in recs if r["type"] == "run")
    res = next(r for r in recs if r["type"] == "result")
    names = {f.name for f in fields(StepRecord)}
    steps = [StepRecord(**{k: v for k, v in r.items() if k in names}) for r in recs if r["type"] == "step"]
    return RunResult(task=run["task"], status=res["status"], answer=res["answer"], success_claimed=res["success_claimed"],
                     steps=steps, usage=Usage(), duration_s=res["duration_s"], safety=SafetyEvents())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--embed", default="auto")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--browser", default="msedge")
    ap.add_argument("--no-skills", action="store_true")
    ap.add_argument("--out", required=True)
    ap.add_argument("--tasks", help="comma-separated task ids to run (default: all three)")
    ap.add_argument("--seed-trajectory", help="compile the skill from this earlier learning run instead of rerunning it")
    ap.add_argument("--seed-passed", action="store_true", help="the seeded learning run passed its checker")
    a = ap.parse_args()
    llm = make_llm(a.model, num_ctx=a.num_ctx)
    mem = Memory(None, embedder=make_embedder(a.embed))
    rows = []
    if a.seed_trajectory:
        from webpilot.skills import SkillStore, compile_skill

        learned = run_from_trajectory(a.seed_trajectory)
        sk = compile_skill(learned)
        if sk is None:
            raise SystemExit("the seed run did not compile into a skill")
        if not a.no_skills:
            SkillStore(mem).save(sk)
        rows.append({"task": "cheapest-mouse", "passed": a.seed_passed, "detail": "learning run (seeded: " + a.seed_trajectory + ")",
                     "steps": learned.n_steps, "model_calls": learned.model_calls, "skill_steps": 0,
                     "duration_s": learned.duration_s, "skill": None, "skill_learned": {"template": sk.template}})
        print(f"seeded skill: {sk.template} ({len(sk.steps)} steps) from a real run of {learned.n_steps} steps, "
              f"{learned.duration_s:.0f} s", flush=True)
    tasks = [t for t in TASKS if not a.tasks or t.id in a.tasks.split(",")]
    for task in tasks:
        rec, res = run_trial(task, llm, shared_memory=mem, browser=a.browser, out_dir=a.out, skills=not a.no_skills)
        row = {"task": task.id, "passed": rec.passed, "detail": rec.detail, "steps": rec.steps,
               "model_calls": rec.model_calls, "skill_steps": rec.skill_steps, "duration_s": rec.duration_s,
               "skill": res.skill, "skill_learned": res.skill_learned}
        rows.append(row)
        print(f"{task.id:<18} {'PASS' if rec.passed else 'FAIL'}  {rec.steps} steps  model calls {rec.model_calls}  "
              f"replayed {rec.skill_steps}  {rec.duration_s:.0f} s  {rec.detail}", flush=True)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "curve.json"), "w", encoding="utf-8") as f:
        json.dump({"model": a.model, "skills": not a.no_skills, "rows": rows}, f, indent=2, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
