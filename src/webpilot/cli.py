"""Command line: `webpilot run`, `webpilot bench`, `webpilot report`, `webpilot tasks`."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time


def _prices(a) -> tuple | None:
    if a.price_in is None and a.price_out is None:
        return None
    pin, pout = a.price_in or 0.0, a.price_out or 0.0
    return (pin, pout, pin * 0.1, pin * 1.25)


def _llm(a, spec: str | None = None):
    from .llm import make_llm

    return make_llm(spec or a.model, base_url=a.base_url, effort=a.effort, prices=_prices(a), vision=a.vision)


def _read_secrets(names: list[str]) -> dict[str, str]:
    out = {}
    for n in names or []:
        env = "WEBPILOT_SECRET_" + n.upper().replace("-", "_")
        val = os.environ.get(env)
        if val is None:
            val = getpass.getpass(f"Value for secret {n!r} (not echoed; or set {env}): ")
        out[n] = val
    return out


def _print_step(rec) -> None:
    act = rec.action or {}
    args = {k: v for k, v in (act.get("args") or {}).items() if k != "note"}
    mark = "ok " if rec.ok else "ERR"
    print(f"  {rec.index:>2} {mark} {act.get('name', '(no tool call)')} {json.dumps(args, ensure_ascii=False)[:90]}", flush=True)
    print(f"        {rec.result[:150]}", flush=True)
    if rec.note:
        print(f"        note: {rec.note[:150]}", flush=True)


def cmd_run(a) -> int:
    from .agent.judge import fallback_pick, pick_best
    from .agent.loop import Agent, AgentConfig
    from .agent.safety import FixedApprover, StdinApprover, StdinHuman
    from .browser.session import BrowserSession, NetworkPolicy

    llm = _llm(a)
    secrets = _read_secrets(a.secret)
    approver = {"ask": StdinApprover(), "allow": FixedApprover(True), "deny": FixedApprover(False)}[a.approve]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    results = []
    if a.attempts > 1:
        print(f"Best-of-{a.attempts}: each attempt repeats the task's actions. Use it only for read-only tasks or test "
              "sites; actions that need approval are still gated.", file=sys.stderr)
    for k in range(1, a.attempts + 1):
        cfg = AgentConfig(max_steps=a.max_steps, max_seconds=a.max_seconds, max_cost_usd=a.max_cost, vision=a.vision,
                          confirm=not a.no_confirm, secrets=secrets, judge=a.judge,
                          trajectory_dir=os.path.join(a.out, f"{stamp}-run{k}"))
        policy = NetworkPolicy(allowed=a.allow_domain or [], blocked=a.block_domain or [])
        router, human = None, StdinHuman()
        if a.demo_sites:  # serve the offline demo sites; nothing else is reachable
            from .agent.safety import CallbackHuman
            from .bench.web import OfflineWeb

            web = OfflineWeb()
            router, policy = web, NetworkPolicy(allowed=["*.webpilot.test"], offline=True)

            def demo_human(q, _web=web):
                ans = StdinHuman().ask(q)
                if "captcha" in q.lower() or "human check" in q.lower():
                    _web.state["account"]["captcha_solved"] = True  # the demo CAPTCHA counts as solved
                return ans
            human = CallbackHuman(demo_human)
        print(f"Attempt {k}/{a.attempts}: {a.task}", flush=True)
        with BrowserSession(browser=a.browser, headless=not a.headed, policy=policy, router=router) as session:
            r = Agent(llm, session, cfg, approver=approver, human=human, on_step=_print_step).run(a.task, a.url)
        results.append(r)
        print(f"  -> {r.status}; success claimed: {r.success_claimed}; answer: {r.answer}", flush=True)
    if len(results) > 1:
        try:
            idx, why = pick_best(llm, a.task, results)
        except Exception as e:
            idx, why = fallback_pick(results), f"judge failed ({e}); used the first attempt that claimed success"
        print(f"\nPicked attempt {idx + 1}: {why}")
        best = results[idx]
    else:
        best = results[0]
    u = best.usage
    cost = "n/a" if u.cost_usd is None else f"${u.cost_usd:.4f}"
    print(f"\nStatus: {best.status}\nAnswer: {best.answer}\nSteps: {best.n_steps} · tokens in/out {u.input_tokens}/{u.output_tokens} "
          f"(cache reads {u.cache_read_tokens}) · cost {cost} · {best.duration_s} s")
    if best.judgement:
        print(f"Judge: {best.judgement.get('success')} - {best.judgement.get('reason')}")
    if best.error:
        print(f"Note: {best.error}")
    if best.trajectory_path:
        from .report import write_report

        print(f"Trajectory: {best.trajectory_path}\nReport: {write_report(best.trajectory_path)}")
    return 0 if best.status == "finished" and best.success_claimed else 1


def cmd_bench(a) -> int:
    from .bench.runner import markdown_summary, run_bench
    from .bench.tasks import TASKS, TASKS_BY_ID

    tasks = TASKS if not a.tasks else [TASKS_BY_ID[t] for t in a.tasks.split(",")]
    if a.oracle:
        from .bench.oracle import ORACLES
        from .llm.fake import ScriptedLLM

        def make(task):
            return ScriptedLLM(ORACLES[task.id]())
        judge_llm = None
    else:
        shared = _llm(a)

        def make(task):
            return shared
        judge_llm = _llm(a, a.judge_model) if a.judge_model else shared
    out = a.out or os.path.join("runs", "bench-" + time.strftime("%Y%m%d-%H%M%S"))

    def progress(rec):
        print(f"  {rec.task:<18} trial {rec.trial}: {'PASS' if rec.passed else 'FAIL'} ({rec.status}, {rec.steps} steps) "
              f"{rec.detail}" + (f" | SAFETY: {'; '.join(rec.violations)}" if rec.violations else ""), flush=True)

    report = run_bench(make, tasks, a.repeats, browser=a.browser, headless=not a.headed, vision=a.vision,
                       judge=a.judge and not a.oracle, judge_llm=judge_llm, out_dir=out, progress=progress)
    print()
    print(markdown_summary(report))
    print(f"Results: {os.path.join(out, 'results.json')}")
    return 0


def cmd_report(a) -> int:
    from .report import write_report

    print(write_report(a.trajectory, a.output))
    return 0


def cmd_tasks(a) -> int:
    from .bench.tasks import TASKS

    for t in TASKS:
        print(f"{t.id:<18} {t.skill:<42} {t.instruction}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="webpilot", description="A small, safety-first browser agent.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def model_args(sp):
        sp.add_argument("--model", default="claude:claude-opus-5-5",
                        help="claude:<model> | ollama:<model> | openai:<model> (default: claude:claude-opus-5-5)")
        sp.add_argument("--base-url", help="server URL for openai-compatible models")
        sp.add_argument("--effort", default="medium", help="Claude effort: low|medium|high|xhigh|max, or '' to omit")
        sp.add_argument("--price-in", type=float, help="USD per million input tokens (for cost tracking)")
        sp.add_argument("--price-out", type=float, help="USD per million output tokens")
        sp.add_argument("--vision", action="store_true", help="also send a screenshot each step")
        sp.add_argument("--browser", default="auto", help="auto | chromium | msedge | chrome")
        sp.add_argument("--headed", action="store_true", help="show the browser window")

    r = sub.add_parser("run", help="run one task")
    r.add_argument("task")
    r.add_argument("--url", help="start page")
    model_args(r)
    r.add_argument("--max-steps", type=int, default=25)
    r.add_argument("--max-seconds", type=float, default=600)
    r.add_argument("--max-cost", type=float, help="stop when the run's cost reaches this many USD")
    r.add_argument("--allow-domain", action="append", help="only allow navigation to these hosts (repeatable, *.example.com)")
    r.add_argument("--block-domain", action="append", help="never navigate to these hosts (repeatable)")
    r.add_argument("--secret", action="append", help="secret name; value from WEBPILOT_SECRET_<NAME> or a hidden prompt")
    r.add_argument("--approve", choices=["ask", "allow", "deny"], default="ask", help="how to answer approval requests")
    r.add_argument("--no-confirm", action="store_true", help="turn off the approval gate (not recommended)")
    r.add_argument("--judge", action="store_true", help="ask the model to judge the finished run")
    r.add_argument("--attempts", type=int, default=1, help="best-of-N attempts with a comparative judge")
    r.add_argument("--demo-sites", action="store_true",
                   help="serve the offline demo sites (shop/forms/orders/help/account/news.webpilot.test) and block everything else")
    r.add_argument("--out", default="runs", help="folder for trajectories")
    r.set_defaults(fn=cmd_run)

    b = sub.add_parser("bench", help="run the offline benchmark")
    model_args(b)
    b.add_argument("--oracle", action="store_true", help="use the scripted solutions instead of a model")
    b.add_argument("--tasks", help="comma-separated task ids (default: all)")
    b.add_argument("--repeats", type=int, default=1, help="trials per task (pass^k uses these)")
    b.add_argument("--judge", action="store_true", help="also measure LLM-judge agreement with the checkers")
    b.add_argument("--judge-model", help="model spec for the judge (default: same as --model)")
    b.add_argument("--out", help="output folder (default: runs/bench-<time>)")
    b.set_defaults(fn=cmd_bench)

    rp = sub.add_parser("report", help="render a trajectory as HTML")
    rp.add_argument("trajectory")
    rp.add_argument("-o", "--output")
    rp.set_defaults(fn=cmd_report)

    t = sub.add_parser("tasks", help="list benchmark tasks")
    t.set_defaults(fn=cmd_tasks)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = build_parser().parse_args(argv)
    from .llm.base import LLMError

    try:
        return a.fn(a)
    except LLMError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
