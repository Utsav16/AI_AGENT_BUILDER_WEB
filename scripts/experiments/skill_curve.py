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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--embed", default="auto")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--browser", default="msedge")
    ap.add_argument("--no-skills", action="store_true")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    llm = make_llm(a.model, num_ctx=a.num_ctx)
    mem = Memory(None, embedder=make_embedder(a.embed))
    rows = []
    for task in TASKS:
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
