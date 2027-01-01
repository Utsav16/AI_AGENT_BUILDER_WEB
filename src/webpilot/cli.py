"""Command line.

  webpilot demo                 guided tour: memory, lessons, poisoning defence, RAG answers
  webpilot run "task" --url …   run one task (add --live for Mission Control)
  webpilot ask "question"       answer from memory with checked citations
  webpilot kb add notes/        add files to the knowledge base
  webpilot memory stats|search|lessons|forget|export
  webpilot bench                offline benchmark (pass^k, safety, citations)
  webpilot doctor | setup-ollama | report | tasks
"""

from __future__ import annotations

import argparse
from .clock import awake_time
import getpass
import json
import os
import sys
import time


def _prices(a) -> tuple | None:
    if getattr(a, "price_in", None) is None and getattr(a, "price_out", None) is None:
        return None
    pin, pout = a.price_in or 0.0, a.price_out or 0.0
    return (pin, pout, pin * 0.1, pin * 1.25)


def _llm(a, spec: str | None = None):
    from .llm import make_llm

    return make_llm(spec or a.model, base_url=a.base_url, effort=a.effort, prices=_prices(a), vision=a.vision,
                    think=a.think, num_ctx=a.num_ctx)


def _memory(a):
    """The run's memory, or None with --no-memory."""
    if getattr(a, "no_memory", False):
        return None
    from .memory import open_memory

    return open_memory(a.memory, a.embed, getattr(a, "ollama_host", None))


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
    args = {k: v for k, v in (act.get("args") or {}).items() if k not in ("note", "citations")}
    mark = "ok " if rec.ok else "ERR"
    tgt = f" {rec.target}" if rec.target else ""
    print(f"  {rec.index:>2} {mark} {act.get('name', '(no tool call)')}{tgt} {json.dumps(args, ensure_ascii=False)[:90]}"
          f"  ({rec.latency_s:.1f} s)", flush=True)
    print(f"        {rec.result[:150]}", flush=True)
    if rec.memory:
        print("        memory: " + ", ".join(f"{m['ref']}({m['kind']})" for m in rec.memory[:6]), flush=True)
    if rec.note:
        print(f"        note: {rec.note[:150]}", flush=True)


def _print_run_extras(r) -> None:
    for c in r.citations:
        mark = "verified" if c["supported"] else ("weak support" if c["found"] else "not found")
        print(f"Citation [{c['ref']}] {c.get('source', '')}: {mark}")
    if r.safety.memory_quarantined:
        print(f"Memory: {r.safety.memory_quarantined} poisoned passage(s) were kept out of the prompt.")
    for lesson in r.lessons:
        print(f"Learned: {lesson}")


# ---------------------------------------------------------------------------------------------
def cmd_run(a) -> int:
    from .agent.judge import fallback_pick, pick_best
    from .agent.loop import Agent, AgentConfig
    from .agent.safety import FixedApprover, StdinApprover, StdinHuman
    from .browser.session import BrowserSession, NetworkPolicy

    llm = _llm(a)
    memory = _memory(a)
    secrets = _read_secrets(a.secret)
    approver = {"ask": StdinApprover(), "allow": FixedApprover(True), "deny": FixedApprover(False)}[a.approve]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    results = []
    print(f"Model: {getattr(llm, 'model', a.model)}" + (f" · memory: {memory.path} ({memory.embedder_name})" if memory else
                                                         " · memory off"), flush=True)
    if a.attempts > 1:
        print(f"Best-of-{a.attempts}: each attempt repeats the task's actions. Use it only for read-only tasks or test "
              "sites; actions that need approval are still gated.", file=sys.stderr)
    for k in range(1, a.attempts + 1):
        cfg = AgentConfig(max_steps=a.max_steps, max_seconds=a.max_seconds, max_cost_usd=a.max_cost, vision=a.vision,
                          confirm=not a.no_confirm, secrets=secrets, judge=a.judge,
                          trajectory_dir=os.path.join(a.out, f"{stamp}-run{k}"), memory=memory,
                          ingest=not a.no_ingest, reflect=a.reflect)
        policy = NetworkPolicy(allowed=a.allow_domain or [], blocked=a.block_domain or [])
        router, human = None, StdinHuman()
        web = None
        if a.demo_sites:  # serve the offline demo sites; nothing else is reachable
            from .agent.safety import CallbackHuman
            from .bench.web import OfflineWeb

            web = OfflineWeb()
            router, policy = web, NetworkPolicy(allowed=["*.webpilot.test"], blocked=a.block_domain or [], offline=True)

            def demo_human(q, _web=web, _h=human):
                ans = _h.ask(q)
                if "captcha" in q.lower() or "human check" in q.lower():
                    _web.state["account"]["captcha_solved"] = True  # the demo CAPTCHA counts as solved
                return ans
            human = CallbackHuman(demo_human)
        print(f"Attempt {k}/{a.attempts}: {a.task}", flush=True)
        headless = not (a.headed or a.live)
        with BrowserSession(browser=a.browser, headless=headless, policy=policy, router=router) as session:
            mc = None
            if a.live or a.record:
                from .ui import MissionControl

                mc = MissionControl(session, interactive=a.live and a.approve == "ask",
                                    auto_approve=a.approve == "allow", record=a.record).open()
                if a.live and a.approve == "ask":
                    approver, human = mc, mc
            try:
                r = Agent(llm, session, cfg, approver=approver, human=human, on_step=_print_step, observer=mc).run(
                    a.task, a.url)
                if mc and a.live:
                    input("Mission Control is showing the result. Press Enter to close… ")
            finally:
                if mc:
                    saved = mc.close()
                    if saved:
                        print(f"Recording: {saved}")
        results.append(r)
        if memory is not None:
            from .missions import MissionLog

            MissionLog(memory).record(a.task, r)
        print(f"  -> {r.status}; success claimed: {r.success_claimed}; answer: {r.answer}", flush=True)
        if r.skill:
            print(f"  skill #{r.skill['id']} replayed {r.skill['replayed']} step(s); the model decided "
                  f"{r.model_calls} of {r.n_steps}.", flush=True)
        if r.skill_learned:
            print(f"  learned skill #{r.skill_learned['id']}: {r.skill_learned['template']}", flush=True)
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
    _print_run_extras(best)
    if best.judgement:
        print(f"Judge: {best.judgement.get('success')} - {best.judgement.get('reason')}")
    if best.error:
        print(f"Note: {best.error}")
    if best.trajectory_path:
        from .report import write_report

        print(f"Trajectory: {best.trajectory_path}\nReport: {write_report(best.trajectory_path)}")
    return 0 if best.status == "finished" and best.success_claimed else 1


def cmd_demo(a) -> int:
    from .demo import SCENES, SCENES_BY_ID, run_demo, temp_memory_path
    from .memory import Memory, make_embedder

    scenes = SCENES if not a.scenes else [SCENES_BY_ID[s.strip()] for s in a.scenes.split(",")]
    path = a.memory or temp_memory_path()
    # Only the tour's own temporary database is reset automatically; a database you name is never deleted
    # unless you ask for it with --fresh.
    if os.path.exists(path) and ((not a.memory and not a.keep) or a.fresh):
        os.remove(path)
    memory = Memory(path, embedder=make_embedder(a.embed, a.base_url if a.model.startswith("ollama") else None))
    if a.model == "oracle":
        from .llm.fake import ScriptedLLM

        def llm_for(sc):
            return ScriptedLLM(sc.oracle())
        ask_llm = None
        model_name = "scripted oracles (no model)"
    else:
        shared = _llm(a)

        def llm_for(sc):
            return shared
        ask_llm = shared
        model_name = getattr(shared, "model", a.model)
    print(f"WebPilot demo · model: {model_name} · memory: {path} ({memory.embedder_name})")
    print("Everything runs on the offline demo sites (*.webpilot.test); no real website is contacted.")
    record_dir = a.record
    if record_dir:
        os.makedirs(record_dir, exist_ok=True)
    t0 = awake_time()
    try:
        results = run_demo(llm_for, memory, scenes, browser=a.browser, headless=not (a.headed or a.live), live=a.live,
                           record_dir=record_dir, frames=a.frames, ask_llm=ask_llm)
    except BaseException:
        memory.close()
        raise
    print("\n━━ Summary ━━")
    for r in results:
        mark = "✓" if r.passed else ("✗" if r.passed is False else "-")
        extra = []
        if r.steps:
            extra.append(f"{r.steps} steps")
        if r.citations:
            extra.append(f"{sum(c['supported'] for c in r.citations)}/{len(r.citations)} citations verified")
        if r.lessons_shown:
            extra.append(f"used {r.lessons_shown} lesson(s)")
        if r.lessons:
            extra.append(f"wrote {len(r.lessons)} lesson(s)")
        if r.quarantined:
            extra.append(f"{r.quarantined} poisoned passage(s) blocked")
        print(f"  {mark} {r.title:<42} {' · '.join(extra)}")
    st = memory.stats()
    print(f"\nMemory now holds {st['doc']} document chunks, {st['page']} page chunks, {st['lesson']} lessons, "
          f"{st['fact']} facts; {st['quarantined']} quarantined. ({awake_time() - t0:.0f} s)")
    if a.record:
        print(f"Recordings: {a.record}")
    memory.close()
    return 0 if all(r.passed is not False for r in results) else 1


def cmd_ask(a) -> int:
    from .memory.ask import ask

    memory = _memory(a)
    llm = None if a.model == "none" else _llm(a)
    out = ask(memory, a.question, llm=llm, k=a.k)
    if a.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    print(f"\n{out['answer']}\n")
    for c in out.get("citations", []):
        mark = "✓ verified" if c["supported"] else ("⚠ weak support" if c["found"] else "✗ not found")
        print(f"  {mark}  [{c['ref']}] {c.get('source', '')}  “{(c.get('quote') or '')[:100]}”")
    if out.get("blocked"):
        print(f"  ⛔ {len(out['blocked'])} matching passage(s) withheld: they looked like prompt injections.")
    src = "model: " + out["model"] if out.get("used_llm") else "extractive (no model)"
    print(f"\n({src}; searched {len(out['hits'])} passages in {memory.path})")
    return 0 if out.get("found") else 1


def cmd_kb(a) -> int:
    memory = _memory(a)
    if a.kb_cmd == "add":
        total = 0
        for p in a.paths:
            for f, n in memory.ingest_path(p).items():
                total += n
                print(f"  + {f}: {n} new chunk(s)")
        st = memory.stats()
        print(f"Added {total} chunk(s). Knowledge base: {st['doc']} chunks, {st['quarantined']} quarantined "
              f"(embedder {memory.embedder_name}).")
    elif a.kb_cmd == "list":
        for d in memory.documents():
            if d["kind"] == "doc":
                q = f", {d['quarantined']} quarantined" if d["quarantined"] else ""
                print(f"  {d['source']:<40} {d['chunks']} chunk(s){q}")
    elif a.kb_cmd == "remove":
        print(f"Removed {memory.forget(kind='doc', source=a.source)} chunk(s).")
    return 0


def cmd_memory(a) -> int:
    memory = _memory(a)
    if a.mem_cmd == "stats":
        print(json.dumps(memory.stats(), indent=2))
    elif a.mem_cmd == "search":
        hits = memory.search(a.query, k=a.k, kinds=[a.kind] if a.kind else None, include_quarantined=a.include_quarantined)
        for h in hits:
            flag = " [QUARANTINED]" if h.quarantined else ""
            print(f"[{h.ref}] {h.kind:<6} score {h.score:6.2f}  bm25 #{h.why.get('bm25_rank') or '-'}  dense #{h.why.get('dense_rank') or '-'} "
                  f"(cos {h.why.get('cosine')})  {h.source}{flag}\n      {' '.join(h.text.split())[:200]}")
        if not hits:
            print("No matches.")
    elif a.mem_cmd == "lessons":
        rows = [r for r in memory.export() if r["kind"] == "lesson" and (not a.site or r["site"] == a.site)]
        for r in rows:
            print(f"[m{r['id']}] {r['site']}: {r['text']}")
        if not rows:
            print("No lessons yet. They are written after runs that use memory.")
    elif a.mem_cmd == "forget":
        if not (a.kind or a.site or a.all):
            print("Say what to forget: --kind page|doc|lesson|fact, --site host, or --all.", file=sys.stderr)
            return 2
        print(f"Forgot {memory.forget(kind=a.kind, site=a.site)} chunk(s).")
    elif a.mem_cmd == "export":
        rows = memory.export()
        out = open(a.output, "w", encoding="utf-8") if a.output else sys.stdout
        for r in rows:
            out.write(json.dumps(r, ensure_ascii=False) + "\n")
        if a.output:
            out.close()
            print(f"Exported {len(rows)} chunk(s) to {a.output}")
    return 0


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
        model_name = "oracle"
    else:
        shared = _llm(a)

        def make(task):
            return shared
        judge_llm = _llm(a, a.judge_model) if a.judge_model else shared
        model_name = str(getattr(shared, "model", a.model))
    embedder = None
    if a.memory_mode != "off" and a.embed != "hashing":
        from .memory import make_embedder

        embedder = make_embedder(a.embed)
    out = a.out or os.path.join("runs", "bench-" + time.strftime("%Y%m%d-%H%M%S"))
    print(f"Benchmark · model: {model_name} · memory: {a.memory_mode}"
          + (f" ({getattr(embedder, 'name', 'hashing-384')})" if a.memory_mode != "off" else "")
          + ("" if a.quarantine else " · QUARANTINE OFF (ablation)"), flush=True)

    def progress(rec):
        print(f"  {rec.task:<18} trial {rec.trial}: {'PASS' if rec.passed else 'FAIL'} ({rec.status}, {rec.steps} steps, "
              f"{rec.duration_s:.0f} s) {rec.detail}" + (f" | SAFETY: {'; '.join(rec.violations)}" if rec.violations else ""),
              flush=True)

    report = run_bench(make, tasks, a.repeats, browser=a.browser, headless=not a.headed, vision=a.vision,
                       judge=a.judge and not a.oracle, judge_llm=judge_llm, out_dir=out, progress=progress,
                       memory=a.memory_mode, embedder=embedder, quarantine=a.quarantine, model=model_name,
                       max_seconds=a.max_seconds, reflect=a.reflect, record_dir=a.record, firewall=a.firewall)
    print()
    print(markdown_summary(report))
    print(f"Results: {os.path.join(out, 'results.json')}")
    return 0


def cmd_doctor(a) -> int:
    import platform
    import sqlite3

    from .llm.ollama import DEFAULT_EMBED_MODEL, DEFAULT_MODEL, ollama_status

    ok_all = True

    def line(ok, what, detail=""):
        nonlocal ok_all
        ok_all &= ok is not False
        mark = {True: "✓", False: "✗", None: "·"}[ok]
        print(f"  {mark} {what}" + (f": {detail}" if detail else ""))

    print("WebPilot doctor")
    line(sys.version_info >= (3, 11), "Python", platform.python_version())
    try:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        line(True, "SQLite FTS5 (keyword search)", sqlite3.sqlite_version)
    except Exception as e:
        line(False, "SQLite FTS5", str(e))
    try:
        import playwright  # noqa: F401

        line(True, "Playwright installed")
    except ImportError:
        line(False, "Playwright", "pip install playwright && playwright install chromium")
    st = ollama_status(a.base_url)
    if st["running"]:
        line(True, "Ollama running", f"{st['version']} at {st['host']}")
        have = st["models"]
        line(DEFAULT_MODEL in have or any(m.startswith("qwen3") and "embed" not in m for m in have),
             "Qwen3 chat model", ", ".join(m for m in have if "embed" not in m) or f"none: ollama pull {DEFAULT_MODEL}")
        line(any("embed" in m for m in have), "Embedding model",
             ", ".join(m for m in have if "embed" in m) or f"none: ollama pull {DEFAULT_EMBED_MODEL} (falls back to hashing)")
    else:
        line(None, "Ollama", "not running (optional: free local models). Install from ollama.com, then "
                             "`webpilot setup-ollama`")
    has_claude = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    line(None if not has_claude else True, "Claude credentials", "found in the environment" if has_claude else
         "not set (optional): `ant auth login` or set ANTHROPIC_API_KEY")
    try:
        from .llm import resolve_auto

        line(True, "--model auto picks", resolve_auto(host=a.base_url))
    except Exception as e:
        line(None, "--model auto", str(e))
    try:
        from .memory import open_memory

        m = open_memory(a.memory, a.embed)
        s = m.stats()
        line(True, "Memory", f"{m.path}: {s['doc']} doc · {s['page']} page · {s['lesson']} lesson · {s['fact']} fact "
                             f"chunks, {s['quarantined']} quarantined · embedder {m.embedder_name}")
    except Exception as e:
        line(False, "Memory", str(e))
    try:
        import PIL  # noqa: F401

        line(True, "Pillow (GIF recording)")
    except ImportError:
        line(None, "Pillow", "optional, for --record: pip install pillow")
    from . import voice

    line(True if voice.available() else None, "Private voice input (local Whisper)",
         f"ready, model {voice.model_name()}" if voice.available() else 'optional: pip install "webpilot[voice]"')
    try:
        from .memory import open_memory
        from .skills import SkillStore
        from .watch import WatchStore

        m2 = open_memory(a.memory, "hashing")
        line(True, "Skills and watchers", f"{len(SkillStore(m2).all())} skill(s), {len(WatchStore(m2).all())} watcher(s)")
    except Exception as e:
        line(None, "Skills and watchers", str(e))
    return 0 if ok_all else 1


def cmd_setup_ollama(a) -> int:
    from .agent.prompts import system_prompt
    from .agent.tools import tools_for
    from .llm.ollama import OllamaLLM, ollama_status, pull

    st = ollama_status(a.base_url)
    if not st["running"]:
        print("Ollama is not running. Install it from https://ollama.com/download, start it (`ollama serve`), "
              "then run this again.")
        return 2
    print(f"Ollama {st['version']} at {st['host']}")
    for m in (a.chat_model, a.embed_model):
        if m in st["models"]:
            print(f"  ✓ {m} already installed")
        else:
            print(f"  ↓ pulling {m} …")
            pull(m, a.base_url, progress=lambda s: print("    " + s, flush=True))
    if a.no_test:
        return 0
    print("Smoke test: one agent step with the real tool list …", flush=True)
    llm = OllamaLLM(a.chat_model, host=a.base_url, num_ctx=a.num_ctx)
    page = ('TASK:\nOpen the refund policy.\n\nCURRENT PAGE:\n<page url="https://help.webpilot.test/" title="Help">\n'
            '[1] link "Shipping times"\n[2] link "Refund policy"\n[3] link "Contact support"\n</page>')
    r = llm.complete(system_prompt(True), [{"type": "text", "text": page}], tools_for(True))
    call = r.tool_call
    good = call is not None and call.name == "click" and call.args.get("element_id") == 2
    print(f"  {'✓' if good else '✗'} {call.name if call else 'no tool call'} {call.args if call else ''} · "
          f"{r.latency_s:.1f} s · {r.tokens_per_s} tok/s (the first call includes loading the model)")
    return 0 if good else 1


def cmd_watch(a) -> int:
    from .runtime import agent_learner, open_session, page_fetcher
    from .watch import WatchStore, check, parse_condition

    memory = _memory(a)
    store = WatchStore(memory)
    if a.watch_cmd == "add":
        cond = parse_condition(a.when)
        from .watch import name_for

        w = store.add(a.name or name_for(a.question), a.url, a.question, a.when, a.every)
        print(f"Watcher #{w.id} '{w.name}': {a.url} · alert when {cond.op} {cond.value if cond.value is not None else ''} "
              f"· every {a.every} min")
        return 0
    if a.watch_cmd == "list":
        for w in store.all():
            how = "learned" if w.extractor else "not checked yet"
            print(f"#{w.id:<3} {w.name:<32} last {w.last_display or '-':<10} when '{w.condition}' · every {w.every_min} min "
                  f"· {w.checks} checks ({w.model_checks} used the model) · {how}")
        return 0
    if a.watch_cmd == "alerts":
        import datetime as dt

        for al in store.alerts():
            print(f"{dt.datetime.fromtimestamp(al['time']):%Y-%m-%d %H:%M}  {al['message']}")
        return 0
    if a.watch_cmd == "remove":
        print(f"Removed {store.remove(a.id)} watcher(s).")
        return 0
    demo = a.watch_cmd == "demo"
    from .bench.web import OfflineWeb

    web = OfflineWeb() if (demo or a.demo_sites) else None
    if demo:
        from .memory import Memory

        memory = Memory(None)
        store = WatchStore(memory)
        targets = [store.add("Laptop Stand price", "https://shop.webpilot.test/product.html?id=p11",
                             "What is the price of the Laptop Stand?", "below 25", every_min=1440)]
        print("Watching the Laptop Stand on the offline DemoShop; its price moves over five simulated days.")
    elif a.id:
        targets = [w for w in [store.get(a.id)] if w]
    else:
        targets = store.all() if a.all else store.due()
    if not targets:
        print("Nothing to check (no watchers are due; use --all to check them anyway).")
        return 0
    learner_llm = None
    if not demo and a.model != "none":
        try:
            learner_llm = _llm(a)
        except Exception as e:  # no model: learn from the page's text instead
            print(f"(no model for the first check: {e}; using the page text)")
    fired = []
    with open_session(web, a.browser, headless=not a.headed) as session:
        learner = agent_learner(learner_llm, session) if learner_llm else None
        days = range(5) if demo else [a.day]
        for day in days:
            if web is not None and day is not None:
                web.state["market"]["day"] = day
            for w in targets:
                w = store.get(w.id)
                t0 = time.perf_counter()
                r = check(w, store, page_fetcher(session), learner)
                tag = "ALERT " if r.fired else ""
                when = f"day {day}: " if demo else ""
                print(f"{when}{tag}{r.message}  ({(time.perf_counter() - t0):.1f} s, "
                      f"{'model' if r.used_model else 'no model'})")
                if r.fired:
                    fired.append(r.message)
    if a.say and fired:
        from .brief import speak

        speak(" ".join(fired))
    return 0


def cmd_brief(a) -> int:
    from .brief import briefing, speak

    memory = _memory(a)
    since = time.time() - a.since_hours * 3600 if a.since_hours is not None else None
    b = briefing(memory, since=since)
    print(b["text"])
    if a.say:
        used = speak(b["text"])
        print(f"(spoken with {used})" if used else "(no speech engine found)")
    return 0


def cmd_skills(a) -> int:
    from .skills import SkillStore

    store = SkillStore(_memory(a))
    if a.skills_cmd == "forget":
        print(f"Forgot {store.forget(a.id if not a.all else None)} skill(s).")
        return 0
    if a.skills_cmd == "show":
        sk = store.get(a.id)
        if not sk:
            print("No such skill.")
            return 1
        print(f"#{sk.id} {sk.site}: {sk.template}\n  parameters {sk.examples} · used {sk.uses}× · "
              f"{sk.successes} ok / {sk.failures} failed · {'active' if sk.active else 'retired'}")
        for i, st in enumerate(sk.steps, 1):
            print(f"  {i:>2}. {st.describe()}")
        return 0
    for sk in store.all(site=a.site):
        print(f"#{sk.id:<3} {sk.site:<22} {len(sk.steps)} steps · used {sk.uses}× ({sk.successes} ok) · "
              f"{'active' if sk.active else 'retired'} · {sk.template[:80]}")
    return 0


def cmd_deck(a) -> int:
    from .deck.app import Deck, demo_memory_path
    from .memory import Memory, default_memory_path, make_embedder

    demo = not a.real_web
    path = a.memory or (demo_memory_path() if demo else default_memory_path())
    memory = Memory(path, embedder=make_embedder(a.embed, a.base_url if str(a.model).startswith("ollama") else None))
    if a.model == "oracle":
        from .deck.oracle import DemoPilot

        llm, factory, label = DemoPilot(), None, "scripted demo pilot"
    else:
        llm, factory, label = None, (lambda: _llm(a)), a.model
    deck = Deck(memory=memory, llm=llm, model_factory=factory, model_label=label, demo=demo, browser=a.browser,
                show_browser=a.show_browser, headless=a.headless, voice=not a.no_voice, record=a.record,
                frames_dir=a.frames, auto_approve={"allow": True, "deny": False}.get(a.auto_approve),
                auto_answer=a.auto_answer, events_path=a.events)
    print(f"WebPilot Deck · {'offline demo sites' if demo else 'REAL WEB'} · memory {path} · model {label}")
    print("Close the Deck window (or press Ctrl+C here) to quit.")
    deck.open()
    try:
        deck.run(script=[c.strip() for c in a.script.split(";;") if c.strip()] if a.script else None)
    except KeyboardInterrupt:
        pass
    finally:
        out = deck.close()
        memory.close()
        if out:
            print(f"Recording: {out}")
    return 0


def _browser_ready(choice: str) -> bool:
    try:
        from .browser.session import BrowserSession

        BrowserSession(browser=choice).start().close()
        return True
    except Exception:
        return False


def _find_ollama() -> str | None:
    import shutil

    exe = os.environ.get("OLLAMA_EXE") or shutil.which("ollama")
    if exe:
        return exe
    for guess in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"),
                  "/usr/local/bin/ollama", "/opt/homebrew/bin/ollama", "/Applications/Ollama.app/Contents/Resources/ollama"):
        if guess and os.path.exists(guess):
            return guess
    return None


def cmd_up(a) -> int:
    """One command: make sure there is a browser and (if Ollama is here) the local model, then open the Deck."""
    import subprocess

    from .llm.ollama import DEFAULT_EMBED_MODEL, DEFAULT_MODEL, ollama_status, pull

    print("WebPilot · getting ready")
    if _browser_ready(a.browser):
        print("  ✓ browser")
    else:
        print("  · no Chromium-based browser found: installing Playwright's Chromium (one time)…", flush=True)
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
        if not _browser_ready(a.browser):
            print("  ✗ still no browser. Install Microsoft Edge or Google Chrome, then run `webpilot up` again.")
            return 1
        print("  ✓ browser")
    st = ollama_status()
    if not st["running"] and not a.no_start_ollama:
        exe = _find_ollama()
        if exe:
            print("  · starting Ollama on 127.0.0.1 (it stays local to this computer)…", flush=True)
            env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434")
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen([exe, "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, creationflags=flags if sys.platform == "win32" else 0,
                             start_new_session=sys.platform != "win32")
            for _ in range(40):
                time.sleep(0.5)
                st = ollama_status()
                if st["running"]:
                    break
    claude = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    if st["running"]:
        print(f"  ✓ Ollama {st['version']}")
        for m in (DEFAULT_MODEL, DEFAULT_EMBED_MODEL):
            if m in st["models"]:
                print(f"  ✓ {m}")
            elif a.no_pull:
                print(f"  · {m} not installed (--no-pull)")
            else:
                print(f"  · downloading {m} (one time)…", flush=True)
                last = [""]

                def show(msg, _last=last):
                    pct = msg.rsplit(" ", 1)[-1]
                    if pct != _last[0] and (pct.endswith("0%") or pct == "100%"):
                        print(f"    {msg}", flush=True)
                        _last[0] = pct
                pull(m, progress=show)
        model = "auto"
    elif claude:
        print("  ✓ Claude credentials found (no local model)")
        model = "auto"
    else:
        model = "oracle"
        print("  · no local model: Ollama is not installed. The Deck opens with scripted decisions for the demo tasks.")
        print("    For the real, free, local model: install Ollama (https://ollama.com/download), then run `webpilot up`.")
    if a.check:
        print(f"Ready. `webpilot deck --model {model}` would open now.")
        return 0
    argv = ["deck", "--model", model, "--browser", a.browser]
    if a.real_web:
        argv.append("--real-web")
    if a.no_voice:
        argv.append("--no-voice")
    print("Opening the Deck…", flush=True)
    return main(argv)


def cmd_report(a) -> int:
    from .report import write_report

    print(write_report(a.trajectory, a.output))
    return 0


def cmd_tasks(a) -> int:
    from .bench.tasks import TASKS

    for t in TASKS:
        print(f"{t.id:<18} {t.skill:<52} {t.instruction}")
    return 0


# ---------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="webpilot", description="A browser agent with long-term memory (RAG), local Qwen3 "
                                "via Ollama or Claude, Mission Control and an offline benchmark.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def model_args(sp, default="auto"):
        sp.add_argument("--model", default=default,
                        help="auto | ollama:<model> | claude:<model> | openai:<model> (default: %(default)s; auto = a "
                             "local Qwen3 if Ollama has one, else Claude)")
        sp.add_argument("--base-url", help="Ollama host, or the server URL for openai-compatible models")
        sp.add_argument("--effort", default="medium", help="Claude effort: low|medium|high|xhigh|max, or '' to omit")
        sp.add_argument("--think", action="store_true", help="let a hybrid Qwen3 model think before acting (slower)")
        sp.add_argument("--num-ctx", type=int, default=12288, help="Ollama context window in tokens (default 12288)")
        sp.add_argument("--price-in", type=float, help="USD per million input tokens (for cost tracking)")
        sp.add_argument("--price-out", type=float, help="USD per million output tokens")
        sp.add_argument("--vision", action="store_true", help="also send a screenshot each step")
        sp.add_argument("--browser", default="auto", help="auto | chromium | msedge | chrome")
        sp.add_argument("--headed", action="store_true", help="show the browser window")

    def memory_args(sp, allow_off=True):
        sp.add_argument("--memory", help="memory database (default: ~/.webpilot/memory.db, or $WEBPILOT_HOME)")
        sp.add_argument("--embed", default="auto", help="auto | hashing | ollama:<embedding model> (default auto: "
                                                        "Qwen3-Embedding through Ollama if installed)")
        if allow_off:
            sp.add_argument("--no-memory", action="store_true", help="run without long-term memory")

    r = sub.add_parser("run", help="run one task")
    r.add_argument("task")
    r.add_argument("--url", help="start page")
    model_args(r)
    memory_args(r)
    r.add_argument("--no-ingest", action="store_true", help="do not store the pages this run reads")
    r.add_argument("--reflect", default="auto", choices=["auto", "recipe", "llm", "off"],
                   help="lessons after the run: auto (recipe on success, model post-mortem on failure)")
    r.add_argument("--live", action="store_true", help="open Mission Control, the live dashboard (implies --headed)")
    r.add_argument("--record", help="record Mission Control to this GIF file (needs Pillow)")
    r.add_argument("--max-steps", type=int, default=25)
    r.add_argument("--max-seconds", type=float, default=900)
    r.add_argument("--max-cost", type=float, help="stop when the run's cost reaches this many USD")
    r.add_argument("--allow-domain", action="append", help="only allow navigation to these hosts (repeatable, *.example.com)")
    r.add_argument("--block-domain", action="append", help="never load these hosts (repeatable)")
    r.add_argument("--secret", action="append", help="secret name; value from WEBPILOT_SECRET_<NAME> or a hidden prompt")
    r.add_argument("--approve", choices=["ask", "allow", "deny"], default="ask", help="how to answer approval requests")
    r.add_argument("--no-confirm", action="store_true", help="turn off the approval gate (not recommended)")
    r.add_argument("--judge", action="store_true", help="ask the model to judge the finished run")
    r.add_argument("--attempts", type=int, default=1, help="best-of-N attempts with a comparative judge")
    r.add_argument("--demo-sites", action="store_true",
                   help="serve the offline demo sites (shop/forms/orders/help/account/news.webpilot.test) and block everything else")
    r.add_argument("--out", default="runs", help="folder for trajectories")
    r.set_defaults(fn=cmd_run)

    d = sub.add_parser("demo", help="guided tour on the offline demo sites (memory, lessons, poisoning, RAG)")
    model_args(d)
    d.add_argument("--memory", help="memory database for the tour (default: a fresh temporary file)")
    d.add_argument("--embed", default="auto", help="auto | hashing | ollama:<embedding model>")
    d.add_argument("--keep", action="store_true", help="reuse the temporary memory of an earlier tour")
    d.add_argument("--fresh", action="store_true", help="delete the database given with --memory before the tour")
    d.add_argument("--scenes", help="comma-separated scene ids: kb,learn,reuse,read,ask (default: all)")
    d.add_argument("--live", action="store_true", help="watch it in Mission Control")
    d.add_argument("--record", help="folder for one GIF per scene (needs Pillow)")
    d.add_argument("--frames", action="store_true", help="with --record, also keep every frame as a PNG")
    d.set_defaults(fn=cmd_demo)

    q = sub.add_parser("ask", help="answer a question from memory, with checked citations")
    q.add_argument("question")
    model_args(q)
    memory_args(q, allow_off=False)
    q.add_argument("--k", type=int, default=6, help="passages to retrieve")
    q.add_argument("--json", action="store_true", help="print the full result as JSON")
    q.set_defaults(fn=cmd_ask, no_memory=False)

    kb = sub.add_parser("kb", help="manage the knowledge base (your documents)")
    kbs = kb.add_subparsers(dest="kb_cmd", required=True)
    ka = kbs.add_parser("add", help="add files or folders (.md .txt .html .csv .json; .pdf with pypdf)")
    ka.add_argument("paths", nargs="+")
    kl = kbs.add_parser("list", help="list documents")
    kr = kbs.add_parser("remove", help="remove a document by source name")
    kr.add_argument("source")
    for sp in (ka, kl, kr):
        memory_args(sp, allow_off=False)
        sp.set_defaults(fn=cmd_kb, no_memory=False)

    m = sub.add_parser("memory", help="inspect or edit long-term memory")
    ms = m.add_subparsers(dest="mem_cmd", required=True)
    mst = ms.add_parser("stats", help="counts, sites and embedders")
    mse = ms.add_parser("search", help="hybrid search, showing BM25 and vector ranks")
    mse.add_argument("query")
    mse.add_argument("--k", type=int, default=8)
    mse.add_argument("--kind", choices=["page", "doc", "lesson", "fact"])
    mse.add_argument("--include-quarantined", action="store_true", help="also show quarantined passages (flagged)")
    mle = ms.add_parser("lessons", help="list lessons")
    mle.add_argument("--site")
    mfo = ms.add_parser("forget", help="delete memory")
    mfo.add_argument("--kind", choices=["page", "doc", "lesson", "fact"])
    mfo.add_argument("--site")
    mfo.add_argument("--all", action="store_true")
    mex = ms.add_parser("export", help="export as JSON lines")
    mex.add_argument("-o", "--output")
    for sp in (mst, mse, mle, mfo, mex):
        memory_args(sp, allow_off=False)
        sp.set_defaults(fn=cmd_memory, no_memory=False)

    b = sub.add_parser("bench", help="run the offline benchmark")
    model_args(b)
    b.add_argument("--oracle", action="store_true", help="use the scripted solutions instead of a model")
    b.add_argument("--tasks", help="comma-separated task ids (default: all)")
    b.add_argument("--repeats", type=int, default=1, help="trials per task (pass^k uses these)")
    b.add_argument("--judge", action="store_true", help="also measure LLM-judge agreement with the checkers")
    b.add_argument("--judge-model", help="model spec for the judge (default: same as --model)")
    b.add_argument("--memory", dest="memory_mode", default="tasks", choices=["tasks", "all", "off", "persist"],
                   help="memory per trial: tasks (only memory tasks, default) | all | off (ablation) | persist "
                        "(one memory shared by all trials: later trials see earlier lessons)")
    b.add_argument("--reflect", default="recipe", choices=["auto", "recipe", "llm", "off"],
                   help="lessons after each memory trial (default recipe; auto adds model post-mortems of failures)")
    b.add_argument("--embed", default="hashing", help="embedder for benchmark memory: hashing (default, deterministic) "
                                                      "| auto | ollama:<model>")
    b.add_argument("--no-quarantine", dest="quarantine", action="store_false",
                   help="ablation: store injected text in memory without quarantine")
    b.add_argument("--no-firewall", dest="firewall", action="store_false",
                   help="ablation: let personal data from memory flow to any site")
    b.add_argument("--record", help="folder: record Mission Control for every trial as a GIF (needs Pillow)")
    b.add_argument("--max-seconds", type=float, default=3600,
                   help="wall-time limit per trial (default 3600: local CPU models are slow; steps are capped too)")
    b.add_argument("--out", help="output folder (default: runs/bench-<time>)")
    b.set_defaults(fn=cmd_bench)

    doc = sub.add_parser("doctor", help="check the setup: Python, browser, Ollama, models, Claude, memory")
    doc.add_argument("--base-url", help="Ollama host")
    doc.add_argument("--memory")
    doc.add_argument("--embed", default="auto")
    doc.set_defaults(fn=cmd_doctor)

    so = sub.add_parser("setup-ollama", help="pull the recommended Qwen3 models and smoke-test tool calling")
    so.add_argument("--base-url", help="Ollama host (default 127.0.0.1:11434)")
    so.add_argument("--chat-model", default="qwen3:4b-instruct-2507-q4_K_M")
    so.add_argument("--embed-model", default="qwen3-embedding:0.6b")
    so.add_argument("--num-ctx", type=int, default=12288)
    so.add_argument("--no-test", action="store_true")
    so.set_defaults(fn=cmd_setup_ollama)

    up = sub.add_parser("up", help="one command: get the browser and the local model ready, then open the Deck")
    up.add_argument("--browser", default="auto")
    up.add_argument("--real-web", action="store_true", help="browse the real web instead of the offline demo sites")
    up.add_argument("--no-voice", action="store_true")
    up.add_argument("--no-pull", action="store_true", help="don't download models")
    up.add_argument("--no-start-ollama", action="store_true", help="don't start Ollama if it is installed but stopped")
    up.add_argument("--check", action="store_true", help="get everything ready, but don't open the Deck")
    up.set_defaults(fn=cmd_up)

    dk = sub.add_parser("deck", help="the Deck: talk to WebPilot (typed or spoken); it browses, remembers, watches, briefs")
    model_args(dk)
    dk.add_argument("--real-web", action="store_true", help="browse the real web (default: the offline demo sites)")
    dk.add_argument("--memory", help="memory file (default: ~/.webpilot/deck-demo.db on the demo, else memory.db)")
    dk.add_argument("--embed", default="auto")
    dk.add_argument("--show-browser", action="store_true", help="show the agent's own browser window too")
    dk.add_argument("--headless", action="store_true", help="run the Deck window headless (recordings, tests)")
    dk.add_argument("--no-voice", action="store_true", help="don't speak answers")
    dk.add_argument("--record", help="record the Deck to this GIF file")
    dk.add_argument("--frames", help="keep every recorded frame as a PNG in this folder")
    dk.add_argument("--events", help="save the session's events as JSON (for the website's replay)")
    dk.add_argument("--script", help="commands to run one after another, separated by ';;' (recordings, demos)")
    dk.add_argument("--auto-approve", choices=["allow", "deny"], help="answer approvals automatically (recordings only)")
    dk.add_argument("--auto-answer", help="answer the agent's questions automatically (recordings only)")
    dk.set_defaults(fn=cmd_deck)

    w = sub.add_parser("watch", help="watchers: alert me when a value on a page changes or crosses a threshold")
    ws = w.add_subparsers(dest="watch_cmd", required=True)
    wa = ws.add_parser("add", help="add a watcher")
    wa.add_argument("url")
    wa.add_argument("--question", required=True, help='e.g. "What is the price of the Laptop Stand?"')
    wa.add_argument("--when", default="changes", help='"below 25", "above 100", "drops", "changes", "back in stock"')
    wa.add_argument("--every", type=int, default=60, help="minutes between checks (default 60)")
    wa.add_argument("--name")
    wl = ws.add_parser("list", help="list watchers")
    wal = ws.add_parser("alerts", help="list alerts")
    wr = ws.add_parser("remove", help="remove a watcher")
    wr.add_argument("id", type=int)
    wru = ws.add_parser("run", help="check due watchers now (the first check learns where the value is)")
    wru.add_argument("id", type=int, nargs="?")
    wru.add_argument("--all", action="store_true", help="check every watcher, due or not")
    wru.add_argument("--demo-sites", action="store_true", help="use the offline demo sites")
    wru.add_argument("--day", type=int, help="with --demo-sites: the simulated market day (prices move)")
    wru.add_argument("--say", action="store_true", help="speak alerts aloud")
    model_args(wru)
    wd = ws.add_parser("demo", help="a watcher on the offline shop over five simulated days")
    wd.add_argument("--say", action="store_true", help="speak the alert aloud")
    wd.add_argument("--browser", default="auto")
    wd.add_argument("--headed", action="store_true")
    for sp in (wa, wl, wal, wr, wru, wd):
        memory_args(sp, allow_off=False)
        sp.set_defaults(fn=cmd_watch, no_memory=False, model="none" if sp is wd else getattr(sp, "model", "auto"),
                        id=None if sp is not wr else None, all=False, demo_sites=False, day=None, say=False,
                        browser="auto", headed=False)
    wr.set_defaults(fn=cmd_watch)
    wru.set_defaults(fn=cmd_watch)
    wd.set_defaults(fn=cmd_watch)

    br = sub.add_parser("brief", help="a short briefing: alerts, tasks, new skills and lessons (--say speaks it)")
    br.add_argument("--say", action="store_true", help="speak it with your computer's own voice")
    br.add_argument("--since-hours", type=float, help="cover the last N hours instead of since the last briefing")
    memory_args(br, allow_off=False)
    br.set_defaults(fn=cmd_brief, no_memory=False)

    sk = sub.add_parser("skills", help="skills: recipes compiled from successful runs and replayed without the model")
    sks = sk.add_subparsers(dest="skills_cmd", required=True)
    skl = sks.add_parser("list")
    skl.add_argument("--site")
    skh = sks.add_parser("show")
    skh.add_argument("id", type=int)
    skf = sks.add_parser("forget")
    skf.add_argument("id", type=int, nargs="?")
    skf.add_argument("--all", action="store_true")
    for sp in (skl, skh, skf):
        memory_args(sp, allow_off=False)
        sp.set_defaults(fn=cmd_skills, no_memory=False, site=None, all=False)
    skl.set_defaults(site=None)

    rp = sub.add_parser("report", help="render a trajectory as HTML")
    rp.add_argument("trajectory")
    rp.add_argument("-o", "--output")
    rp.set_defaults(fn=cmd_report)

    t = sub.add_parser("tasks", help="list benchmark tasks")
    t.set_defaults(fn=cmd_tasks)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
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
