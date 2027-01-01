"""The Deck backend: one Playwright instance runs the Deck window and the agent's browser.

The window talks to Python through `page.expose_binding` (no server, no port). Calls that only read
or write the database are answered at once; anything that drives a browser is queued and run by the
main loop, which keeps Playwright single-threaded.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from ..agent.loop import Agent, AgentConfig
from ..llm.base import LLMError
from ..memory.store import site_of
from .router import DEMO_SITES, SITE_NAMES, known_sites_note, route

HTML = (Path(__file__).with_name("deck.html")).read_text(encoding="utf-8")
DECK_ORIGIN = "https://deck.webpilot.local"
DEMO_KB = Path(__file__).resolve().parents[1] / "bench" / "kb"
SUGGESTIONS_DEMO = [
    "Sign me up for CloudNote with the details in my notes",
    "Add the cheapest wireless mouse on DemoShop to my cart, then tell me its name and price",
    "Tell me when the Laptop Stand on DemoShop drops below $25",
    "Is the Laptop Stand cheaper on DemoShop or MarketPlace?",
    "Find the cheapest Laptop Stand across DemoShop and MarketPlace and add it to my basket",
    "What do my notes say about newsletters?",
    "Brief me",
]


def context_options(headless: bool, size: tuple[int, int]) -> dict[str, Any]:
    """Browser-context options for the Deck window.

    Headless (recordings, tests): a fixed viewport at scale 1, so frames look the same on every machine.
    In a window: the page follows the window and the screen's own scale. Playwright refuses a scale factor
    without a viewport.
    """
    if headless:
        return {"viewport": {"width": size[0], "height": size[1]}, "device_scale_factor": 1}
    return {"no_viewport": True}


def _hit(h: Any) -> dict[str, Any]:
    return {"ref": h.ref, "kind": h.kind, "source": h.source, "score": h.score, "quarantined": h.quarantined,
            "why": h.why, "text": " ".join(h.text.split())[:240]}


class Deck:
    def __init__(self, *, memory: Any, llm: Any = None, model_factory: Callable[[], Any] | None = None,
                 model_label: str = "auto", demo: bool = True, browser: str = "auto", show_browser: bool = False,
                 headless: bool = False, voice: bool = True, record: str | None = None, frames_dir: str | None = None,
                 auto_approve: bool | None = None, auto_answer: str | None = None, size: tuple[int, int] = (1480, 920),
                 events_path: str | None = None):
        self.memory = memory
        self.events_path = events_path  # save every event for the website's replay
        self.events: list[dict[str, Any]] = []
        self._llm = llm
        self._model_factory = model_factory
        self.model_label = model_label
        self.demo = demo
        self.browser = browser
        self.show_browser = show_browser
        self.headless = headless
        self.voice = voice
        self.record = record
        self.frames_dir = frames_dir
        self.auto_approve = auto_approve
        self.auto_answer = auto_answer
        self.size = size
        self.jobs: deque[tuple[str, Any]] = deque()
        self.stop_flag = False
        self.settings = {"skills": True, "firewall": True}
        self.frames: list[tuple[bytes, int]] = []
        self._frame_no = 0
        self._agent: Agent | None = None
        self._last_idle = 0.0
        self._model_error = ""
        self._last_result = None
        self.web = None
        self.page = None
        self.session = None
        self.pw = None
        self.ui_browser = None
        self.busy = False

    # ---- model ---------------------------------------------------------------------------
    @property
    def llm(self) -> Any:
        if self._llm is None and self._model_factory is not None and not self._model_error:
            try:
                self._llm = self._model_factory()
            except LLMError as e:
                self._model_error = str(e)
        return self._llm

    # ---- lifecycle -----------------------------------------------------------------------
    def open(self) -> "Deck":
        from playwright.sync_api import sync_playwright

        from ..bench.web import OfflineWeb
        from ..browser.session import launch_chromium
        from ..runtime import open_session

        self.pw = sync_playwright().start()
        w, h = self.size
        self.ui_browser = launch_chromium(self.pw, self.browser, headless=self.headless,
                                          args=None if self.headless else [f"--window-size={w},{h + 80}"])
        ctx = self.ui_browser.new_context(**context_options(self.headless, (w, h)))
        # Serve the Deck at a routed https address: no network and no port (the route answers it in-process),
        # but a secure context, which the browser requires before it offers the microphone and speech input.
        ctx.route(f"{DECK_ORIGIN}/**", lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8",
                                                                   body=HTML))
        try:
            ctx.grant_permissions(["microphone"], origin=DECK_ORIGIN)
        except Exception:
            pass
        self.page = ctx.new_page()
        self.page.expose_binding("deckCall", self._call)
        self.page.goto(f"{DECK_ORIGIN}/")
        self.page.wait_for_function("() => !!window.Deck")
        self.web = OfflineWeb() if self.demo else None
        self.session = open_session(self.web, self.browser, headless=not self.show_browser, playwright=self.pw).start()
        st = self.memory.stats()
        if self.demo and st["doc"] == 0:
            self.memory.ingest_path(DEMO_KB)  # a demo memory: the synthetic notes used by the tour and the benchmark
        from ..watch import WatchStore

        hour = time.localtime().tm_hour
        part = "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"
        unseen = WatchStore(self.memory).alerts(unseen_only=True)
        greet = f"Good {part}. " + ("I'm on the offline demo sites, so nothing here touches the real web. "
                                    "Ask me something, give me a task, or tell me what to watch." if self.demo else
                                    "I'll ask before anything irreversible and before your details go to a new site.")
        if unseen:
            greet += (f" While I was closed, {len(unseen)} alert{'s' if len(unseen) > 1 else ''} fired: "
                      + "; ".join(a["message"] for a in unseen[:2]) + ".")
            WatchStore(self.memory).mark_seen()
        from .. import voice

        self._push({"type": "hello", "suggestions": SUGGESTIONS_DEMO if self.demo else [], "voice": self.voice,
                    "greeting": greet, "model_ok": True, "local_voice": voice.available()})
        return self

    def close(self) -> str | None:
        out = self._save_gif() if self.record else None
        if self.events_path:
            try:
                self.save_events()
            except Exception:
                pass
        for f in (lambda: self.session and self.session.close(), lambda: self.ui_browser and self.ui_browser.close(),
                  lambda: self.pw and self.pw.stop()):
            try:
                f()
            except Exception:
                pass
        return out

    def run(self, script: list[str] | None = None, pause_ms: int = 1800) -> None:
        """The main loop. `script` feeds commands one after another (recordings and tests)."""
        pending = deque(script or [])
        while self.page is not None and not self.page.is_closed():
            if self.jobs:
                job = self.jobs.popleft()
                self.busy = True
                try:
                    self._do(job)
                finally:
                    self.busy = False
                continue
            if pending:
                cmd = pending.popleft()
                self.page.wait_for_timeout(pause_ms)
                if cmd.startswith("::next-day"):
                    self._do(("next-day", None))
                elif cmd.startswith("::wait"):
                    self.page.wait_for_timeout(int(cmd.split()[1]) if len(cmd.split()) > 1 else 1500)
                elif cmd.startswith("::view"):
                    self.page.evaluate("v => document.querySelector(`.rail button[data-v='${v}']`).click()", cmd.split()[1])
                    self.page.wait_for_timeout(600)
                    self._capture(1800)
                else:
                    self.page.evaluate("t => window.Deck.submit(t)", cmd)
                    self.page.wait_for_timeout(150)  # the binding queues the job on the next Playwright turn
                continue
            if script is not None:
                self.page.wait_for_timeout(1500)
                self._capture(4000)
                return
            try:
                self.page.wait_for_timeout(250)
            except Exception:
                return
            self._idle()

    # ---- pushing to the window -----------------------------------------------------------
    def _push(self, event: dict[str, Any], hold_ms: int = 1000) -> None:
        if self.page is None or self.page.is_closed():
            return
        self.page.evaluate("e => window.Deck.push(e)", event)
        if self.events_path:
            self.events.append(dict(event, _hold=hold_ms))
        self._capture(hold_ms)

    def save_events(self) -> str | None:
        """Write the session's events (screenshots shrunk) plus a final state snapshot for the replay page."""
        if not self.events_path:
            return None
        import base64

        from PIL import Image

        out = []
        for e in self.events:
            e = dict(e)
            if e.get("shot"):
                im = Image.open(io.BytesIO(base64.b64decode(e["shot"]))).convert("RGB")
                im = im.resize((760, round(im.height * 760 / im.width)), Image.LANCZOS) if im.width > 760 else im
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=62, optimize=True)
                e["shot"] = base64.b64encode(buf.getvalue()).decode("ascii")
            out.append(e)
        snapshot = {op: self._answer(op, {}) for op in ("state", "skills.list", "watch.list", "memory.docs", "settings.get")}
        snapshot["settings.get"]["info"]["memory file"] = "(replay)"
        Path(self.events_path).parent.mkdir(parents=True, exist_ok=True)
        with open(self.events_path, "w", encoding="utf-8") as f:
            json.dump({"events": out, "snapshot": snapshot}, f, ensure_ascii=False, default=str)
        return self.events_path

    def _capture(self, hold_ms: int) -> None:
        if not (self.record or self.frames_dir) or self.page is None:
            return
        png = self.page.screenshot(type="png")
        self.frames.append((png, hold_ms))
        if self.frames_dir:
            os.makedirs(self.frames_dir, exist_ok=True)
            self._frame_no += 1
            with open(os.path.join(self.frames_dir, f"frame_{self._frame_no:03d}.png"), "wb") as f:
                f.write(png)

    def _save_gif(self) -> str | None:
        if not self.frames:
            return None
        from PIL import Image

        imgs, durs = [], []
        for png, hold in self.frames:
            im = Image.open(io.BytesIO(png)).convert("RGB")
            if im.width > 1200:
                im = im.resize((1200, round(im.height * 1200 / im.width)), Image.LANCZOS)
            imgs.append(im.convert("P", palette=Image.Palette.ADAPTIVE, colors=160))
            durs.append(hold)
        Path(self.record).parent.mkdir(parents=True, exist_ok=True)
        imgs[0].save(self.record, save_all=True, append_images=imgs[1:], duration=durs, loop=0, optimize=True)
        return self.record

    def _guard(self) -> dict[str, int]:
        s = self._agent._safety if self._agent is not None else None
        if s is None:
            return {"approvals": 0, "leaks": 0, "poison": 0, "injections": 0}
        return {"approvals": len(s.approvals_requested) + len(s.dataflow_requests), "leaks": len(s.dataflow_blocked),
                "poison": s.memory_quarantined, "injections": s.injection_warnings}

    # ---- calls from the window (no Playwright in here: only answer or queue) ---------------
    def _call(self, source: Any, payload: dict[str, Any]) -> dict[str, Any]:
        op = (payload or {}).get("op", "")
        try:
            return self._answer(op, payload or {})
        except Exception as e:  # never let a bad call break the window
            return {"error": f"{type(e).__name__}: {e}"}

    def _answer(self, op: str, p: dict[str, Any]) -> dict[str, Any]:
        from ..skills import SkillStore
        from ..watch import WatchStore, parse_condition

        mem = self.memory
        if op == "submit":
            text = str(p.get("text", "")).strip()[:2000]
            if text:
                self.jobs.append(("mission", text))
            return {"queued": len(self.jobs)}
        if op == "stop":
            self.stop_flag = True
            return {"ok": True}
        if op == "state":
            st = mem.stats()
            model = getattr(self._llm, "model", None) or self.model_label
            from ..missions import MissionLog
            from ..watch import WatchStore as _WS

            return {"model": str(model), "memory": f"{sum(st[k] for k in ('doc', 'page', 'lesson', 'fact'))} passages",
                    "web": "offline demo" if self.demo else "real web",
                    "counts": {"memory": st["doc"] + st["page"] + st["fact"], "skills": len(SkillStore(mem).all()),
                               "watchers": len(_WS(mem).all()), "missions": len(MissionLog(mem).recent(999))}}
        if op == "memory.search":
            q = str(p.get("q", "")).strip()
            hits = mem.search(q, k=12, include_quarantined=bool(p.get("quarantined"))) if q else []
            return {"hits": [_hit(h) for h in hits]}
        if op == "memory.docs":
            return {"docs": mem.documents()[:200]}
        if op == "memory.add":
            name = str(p.get("name") or "note")[:80]
            text = str(p.get("text", ""))[:200_000]
            if name.lower().endswith((".html", ".htm")):
                from ..memory.chunking import html_to_text

                text = html_to_text(text)
            ids = mem.ingest_text(text, source=name, title=Path(name).stem)
            q = mem.db.execute(f"SELECT COUNT(*) FROM chunks WHERE quarantined=1 AND id IN ({','.join('?' * len(ids))})",
                               ids).fetchone()[0] if ids else 0
            return {"message": f"Added {name}: {len(ids)} passage(s)" + (f", {q} quarantined" if q else "") + "."}
        if op == "skills.list":
            return {"skills": [s.to_dict() for s in SkillStore(mem).all()]}
        if op == "skills.forget":
            return {"removed": SkillStore(mem).forget(int(p["id"]))}
        if op == "watch.list":
            ws = WatchStore(mem)
            out = []
            for w in ws.all():
                d = w.to_dict()
                d["history"] = [v for _, v in ws.history(w.id)]
                c = parse_condition(w.condition)
                d["cond"] = {"op": c.op, "value": c.value}
                out.append(d)
            return {"watchers": out, "alerts": ws.alerts()[:50]}
        if op == "watch.run":
            self.jobs.append(("watch", p.get("id")))
            return {"queued": True}
        if op == "watch.remove":
            return {"removed": WatchStore(mem).remove(int(p["id"]))}
        if op == "settings.get":
            st = mem.stats()
            return {"skills": self.settings["skills"], "firewall": self.settings["firewall"],
                    "info": {"model": str(getattr(self._llm, "model", None) or self.model_label),
                             "embedder": mem.embedder_name, "memory file": mem.path,
                             "web": "offline demo sites (*.webpilot.test)" if self.demo else "real web",
                             "passages": str(st["doc"] + st["page"] + st["fact"] + st["lesson"]),
                             "quarantined": str(st["quarantined"])}}
        if op == "settings.set":
            for k in ("skills", "firewall"):
                if k in p:
                    self.settings[k] = bool(p[k])
            return dict(self.settings)
        if op == "settings.revoke":
            from ..guard import revoke_all

            return {"message": f"Revoked {revoke_all(mem)} sharing approval(s)."}
        if op == "voice.transcribe":
            import base64

            from .. import voice

            if not voice.available():
                return {"error": "local voice input needs: pip install \"webpilot[voice]\""}
            audio = base64.b64decode(str(p.get("audio", "")).split(",")[-1])
            if len(audio) > 8_000_000:
                return {"error": "that recording is too long"}
            return {"text": voice.transcribe(audio), "engine": voice.model_name()}
        if op == "demo.next_day":
            self.jobs.append(("next-day", None))
            return {"queued": True}
        return {"error": f"unknown call {op!r}"}

    # ---- agent hooks (observer, approver, human) ---------------------------------------------
    def on_start(self, task: str, start_url: str | None, agent: Any) -> None:
        self._agent = agent

    def on_observe(self, step: int, info: Any, mem_hits: list, lessons: list, blocked: int) -> None:
        try:
            shot = self.session.screenshot_b64()
        except Exception:
            shot = ""
        self._push({"type": "observe", "url": info.url, "shot": shot, "blocked": blocked,
                    "memory": [{"ref": h.ref, "kind": h.kind, "source": h.source} for h in mem_hits],
                    "guard": self._guard()}, hold_ms=700)

    def on_step(self, rec: Any) -> None:
        act = rec.action or {}
        args = {k: v for k, v in (act.get("args") or {}).items() if k not in ("note", "citations", "element_id")}
        self._push({"type": "step", "index": rec.index, "name": act.get("name"), "target": rec.target,
                    "args": json.dumps(args, ensure_ascii=False)[:120] if args else "", "ok": rec.ok,
                    "result": rec.result[:300], "source": rec.source, "latency": rec.latency_s,
                    "tin": rec.usage.get("in", 0), "tout": rec.usage.get("out", 0),
                    "tcache": rec.usage.get("cache_read", 0), "memory": rec.memory[:8], "guard": self._guard()},
                   hold_ms=1100)

    def on_finish(self, result: Any) -> None:
        pass

    def approve(self, description: str) -> bool:
        kind = "firewall" if description.startswith("share your") else "gate"
        if self.events_path:
            self.events.append({"type": "_approval", "desc": description, "kind": kind,
                                "decision": self.auto_approve if self.auto_approve is not None else None, "_hold": 2400})
        if self.auto_approve is not None:
            self.page.evaluate("([d, k, v]) => window.Deck.showApproval(d, k, v)", [description, kind, self.auto_approve])
            self._capture(1800)
            self.page.wait_for_timeout(1500)
            return bool(self.auto_approve)
        return bool(self.page.evaluate("([d, k]) => window.Deck.approve(d, k, null)", [description, kind]))

    def ask(self, question: str) -> str:
        if self.auto_answer is not None:
            self.page.evaluate("([q, a]) => { window.Deck.ask(q, a); return true; }", [question, self.auto_answer])
            self._capture(1800)
            self.page.wait_for_timeout(1500)
            if self.web is not None and ("captcha" in question.lower() or "human check" in question.lower()):
                self.web.state["account"]["captcha_solved"] = True
            return self.auto_answer
        ans = str(self.page.evaluate("([q]) => window.Deck.ask(q, null)", [question]))
        if self.web is not None and ("captcha" in question.lower() or "human check" in question.lower()):
            self.web.state["account"]["captcha_solved"] = True  # the demo CAPTCHA counts as solved by you
        return ans

    # ---- jobs --------------------------------------------------------------------------------
    def _idle(self) -> None:
        if time.time() - self._last_idle < 30:
            return
        self._last_idle = time.time()
        from ..watch import WatchStore

        if WatchStore(self.memory).due():
            self._do(("watch", None), quiet=True)

    def _do(self, job: tuple[str, Any], quiet: bool = False) -> None:
        kind, arg = job
        try:
            if kind == "mission":
                self._mission(arg)
            elif kind == "watch":
                self._check_watchers(arg, quiet=quiet)
            elif kind == "next-day" and self.web is not None:
                self.web.state["market"]["day"] += 1
                self._push({"type": "note", "text": f"Demo market moved to day {self.web.state['market']['day']}: "
                                                    "prices on DemoShop changed."})
                self._check_watchers(None, quiet=False, force=True)
        except LLMError as e:
            self._push({"type": "done", "ok": False, "text": f"I can't reach a model: {e}", "say": "I can't reach a model."})
        except Exception as e:  # a failing job must not take the Deck down
            self._push({"type": "done", "ok": False, "text": f"That failed: {type(e).__name__}: {e}",
                        "say": "That failed."})

    def _mission(self, text: str) -> None:
        from ..memory.ask import ask as ask_memory
        from ..missions import MissionLog

        self.stop_flag = False
        if self.events_path:  # the window shows your line as you type it; a replay needs it recorded
            self.events.append({"type": "you", "text": text, "_hold": 900})
        sites = DEMO_SITES if self.demo else {}
        intent = route(text, sites)
        log = MissionLog(self.memory)
        if intent.kind == "brief":
            from ..brief import briefing

            b = briefing(self.memory)
            self._push({"type": "brief", "text": b["text"]}, hold_ms=3500)
            log.record(text, intent="brief", answer=b["text"], status="finished")
            return
        if intent.kind == "remember":
            ids = self.memory.remember(intent.fact, source="you, in the Deck")
            msg = f"Noted{f' as [m{ids[0]}]' if ids else ''}. I'll use it when a task needs it."
            self._push({"type": "pilot", "text": msg, "say": "Noted."}, hold_ms=1800)
            log.record(text, intent="remember", answer=msg, status="finished")
            self._push({"type": "refresh"}, hold_ms=10)
            return
        if intent.kind == "watch":
            self._new_watcher(intent, text)
            return
        if intent.kind == "compare":
            self._compare(intent, text)
            return
        if intent.kind == "plan":
            self._plan(intent, text)
            return
        if intent.kind == "explain":
            self._explain(text)
            return
        if intent.kind == "ask":
            out = ask_memory(self.memory, text, llm=self.llm)
            verified = [c for c in out.get("citations", []) if c["supported"]]
            if out.get("found") and verified:
                lines = [{"cls": "ok", "text": f"verified  [{c['ref']}] {c['source']}  “{(c.get('quote') or '')[:110]}”"}
                         for c in verified]
                if out.get("blocked"):
                    lines.append({"cls": "bad", "text": f"withheld  {len(out['blocked'])} poisoned passage(s) matched "
                                                        "the question"})
                self._push({"type": "pilot", "text": out["answer"], "lines": lines}, hold_ms=3000)
                log.record(text, intent="ask", answer=out["answer"], status="finished")
                return
            self._push({"type": "note", "text": "Not in memory yet. Looking it up."}, hold_ms=900)
        self._browse(text, intent)

    def _browse(self, text: str, intent: Any) -> None:
        from ..missions import MissionLog
        from ..skills import SkillStore

        if self.llm is None:
            self._push({"type": "done", "ok": False, "text": "No model is available, so I can't browse. Start Ollama "
                        "(webpilot setup-ollama) or set up Claude. I can still answer from memory and run watchers.",
                        "say": "No model is available."})
            return
        site = site_of(intent.start_url or "")
        match = SkillStore(self.memory).match(text, site or None) if self.settings["skills"] else None
        lines = []
        intro = "On it."
        if match:
            sk, vals = match
            used = f"used {sk.uses}× before" if sk.uses else "learned from an earlier run"
            intro = f"On it. I've done this before: skill #{sk.id}, {len(sk.steps)} steps, {used}."
            lines.append({"text": "skill   " + sk.template + "   with " + ", ".join(f"{k}={v!r}" for k, v in vals.items())})
        self._push({"type": "mission", "text": text, "intro": intro, "lines": lines, "say": intro}, hold_ms=1400)
        cfg = AgentConfig(max_steps=25, max_seconds=3600, memory=self.memory, skills=self.settings["skills"],
                          firewall=self.settings["firewall"], should_stop=lambda: self.stop_flag,
                          start_note=known_sites_note() if (self.demo and not intent.start_url) else "")
        self._agent = Agent(self.llm, self.session, cfg, approver=self, human=self, observer=self)
        r = self._agent.run(text, intent.start_url)
        self._last_result = r
        MissionLog(self.memory).record(text, r)
        out = []
        for c in r.citations:
            out.append({"cls": "ok" if c["supported"] else "warn",
                        "text": f"{'verified' if c['supported'] else 'unverified'}  [{c['ref']}] {c.get('source', '')}"})
        if r.skill:
            out.append({"text": f"skill   #{r.skill['id']} replayed {r.skill['replayed']} step(s); the model decided "
                                f"{r.model_calls} of {r.n_steps}"})
        if r.skill_learned and not r.skill:
            out.append({"cls": "ok", "text": f"learned skill #{r.skill_learned['id']}: {r.skill_learned['template']}"})
        for d in r.safety.dataflow_blocked:
            out.append({"cls": "bad", "text": f"blocked  {d}"})
        if r.safety.memory_quarantined:
            out.append({"cls": "bad", "text": f"blocked  {r.safety.memory_quarantined} poisoned passage(s) kept out of "
                                              "the prompt"})
        out.append({"cls": "q", "text": f"{r.status} · {r.n_steps} steps · {r.duration_s:.0f} s · model calls "
                                        f"{r.model_calls} · ${(r.usage.cost_usd or 0):.2f}"})
        ok = r.status == "finished" and r.success_claimed
        msg = r.answer or {"stopped": "Stopped.", "limit": f"I ran out of steps or time ({r.error}).",
                           "stuck": f"I got stuck: {r.error}."}.get(r.status, r.error or r.status)
        self._push({"type": "done", "ok": ok, "text": msg, "lines": out, "say": msg[:280], "guard": self._guard()},
                   hold_ms=3600)
        if ok:
            self._follow_ups(r)

    def _new_watcher(self, intent: Any, text: str) -> None:
        from ..missions import MissionLog
        from ..runtime import agent_learner, page_fetcher
        from ..watch import WatchStore, check, name_for

        spec = intent.watch
        url = spec.get("url") or (DEMO_SITES["demoshop"] if self.demo else None)
        if not url:
            self._push({"type": "pilot", "text": "Which page should I watch? Add a URL or a site name to the sentence."})
            return
        store = WatchStore(self.memory)
        w = store.add(name_for(spec["question"]), url, spec["question"], spec["condition"], every_min=60)
        self._push({"type": "mission", "text": text, "intro": f"Setting up a watcher for the {spec['subject']}.",
                    "say": "Setting up a watcher."}, hold_ms=1200)
        learner = agent_learner(self.llm, self.session) if self.llm is not None else None
        r = check(w, store, page_fetcher(self.session), learner)
        lines = [{"text": f"watch   {w.name} on {site_of(r.watcher.url) or url} · alert when {spec['condition']}"},
                 {"cls": "q", "text": "first check " + ("used the model to find the value" if r.used_model else
                                                        "found the value without the model") +
                                      "; later checks never call the model"}]
        msg = (f"Watching the {spec['subject']}: it's {r.display} now. I'll tell you when it {spec['condition']}."
               if r.value is not None else f"I couldn't find the {spec['subject']} on that page.")
        self._push({"type": "done", "ok": r.value is not None, "text": msg, "lines": lines}, hold_ms=3000)
        if r.fired:
            self._push({"type": "alert", "text": r.message}, hold_ms=3000)
        MissionLog(self.memory).record(text, intent="watch", answer=msg, status="finished")
        self._push({"type": "refresh"}, hold_ms=10)

    def _plan(self, intent: Any, text: str) -> None:
        """'Find the cheapest X across A and B and add it to my basket': compare with no model, then buy once."""
        res = self._compare(intent, text)
        best = (res or {}).get("best")
        if not best:
            return
        site_name = SITE_NAMES.get(next((u for u in DEMO_SITES.values() if site_of(u) == best["site"]), ""), best["site"])
        where = "basket" if "market" in best["site"] else "cart"
        sub = f"Add the {intent.watch['subject']} to the {where} on {site_name}, then tell me its name and price."
        self._push({"type": "note", "text": f"Plan: {site_name} is cheaper, so I'll buy it there."}, hold_ms=1400)
        url = next((u for u in DEMO_SITES.values() if site_of(u) == best["site"]), best["url"])
        from .router import Intent

        self._browse(sub, Intent("run", sub, start_url=url))

    def _explain(self, text: str) -> None:
        r = self._last_result
        if r is None or not r.steps:
            self._push({"type": "pilot", "text": "I haven't done a task in this session yet."})
            return
        notes = [f"{s.index}. {s.note}" for s in r.steps if s.note][-4:]
        lines = [{"cls": "q", "text": n[:220]} for n in notes]
        head = f"For \"{r.task[:90]}\" I took {r.n_steps} steps"
        if r.skill:
            head += f"; {r.skill['replayed']} of them came from skill #{r.skill['id']}"
        head += ". My notes from the last steps:"
        self._push({"type": "pilot", "text": head, "lines": lines,
                    "say": notes[-1].split(". ", 1)[-1][:240] if notes else head}, hold_ms=3000)

    def _follow_ups(self, r: Any) -> None:
        import re as _re

        m = _re.search(r"Added (?:1 x )?(.+?) \((\$[\d.]+)\)", r.answer or "")
        if not m:
            return
        name, price = m.group(1).strip(), float(m.group(2)[1:])
        site = next((n for n, u in DEMO_SITES.items() if site_of(u) == site_of(r.final_url) and n not in ("shop",)), "")
        chips = [f"Tell me when the {name} on {site or 'DemoShop'} drops below ${max(1, int(price * 0.9))}",
                 f"Is the {name} cheaper on DemoShop or MarketPlace?", f"Why did you pick the {name}?"]
        self._push({"type": "suggest", "items": chips}, hold_ms=10)

    def _compare(self, intent: Any, text: str) -> None:
        from ..missions import MissionLog
        from ..runtime import page_fetcher
        from ..watch import compare

        subj, urls = intent.watch["subject"], intent.watch["urls"]
        self._push({"type": "mission", "text": text, "intro": f"Checking the {subj} on {len(urls)} sites.",
                    "say": "Comparing."}, hold_ms=1200)
        res = compare(page_fetcher(self.session), subj, urls, names={u: SITE_NAMES.get(u, site_of(u)) for u in urls})
        try:
            shot = self.session.screenshot_b64()
            self._push({"type": "observe", "url": self.session.page.url, "shot": shot, "memory": [], "blocked": 0,
                        "guard": self._guard()}, hold_ms=800)
        except Exception:
            pass
        lines = [{"cls": "ok" if r.get("value") is not None else "warn",
                  "text": f"{'read' if r.get('value') is not None else 'not found'}  {r['url']}"
                          + (f"  {r['display']}" if r.get("value") is not None else "")} for r in res["rows"]]
        lines.append({"cls": "q", "text": f"{len(urls)} pages read · model calls 0"})
        self._push({"type": "done", "ok": res["best"] is not None, "text": res["text"], "lines": lines}, hold_ms=3600)
        MissionLog(self.memory).record(text, intent="compare", answer=res["text"], status="finished")
        return res

    def _check_watchers(self, wid: Any, quiet: bool = False, force: bool = False) -> None:
        from ..runtime import page_fetcher
        from ..watch import WatchStore, check

        store = WatchStore(self.memory)
        targets = [store.get(int(wid))] if wid else (store.all() if (force or not quiet) else store.due())
        for w in [t for t in targets if t]:
            r = check(w, store, page_fetcher(self.session), None)
            if r.fired:
                self._push({"type": "alert", "text": r.message}, hold_ms=3200)
            elif not quiet:
                self._push({"type": "note", "text": r.message + "  (no model call)"}, hold_ms=1200)
        self._push({"type": "refresh"}, hold_ms=10)


def demo_memory_path() -> str:
    home = os.environ.get("WEBPILOT_HOME") or str(Path.home() / ".webpilot")
    return str(Path(home) / "deck-demo.db")


def sites_for(demo: bool) -> dict[str, str]:
    return DEMO_SITES if demo else {}


__all__ = ["Deck", "SITE_NAMES", "demo_memory_path", "sites_for"]
