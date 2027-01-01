"""Mission Control: a live dashboard for a run, in its own browser window.

It shows the agent's page, every step, the memory passages retrieved for the step (with refs and
scores), lessons from earlier runs, the model's reasoning, safety counters and token metrics. You
answer approvals and the agent's questions in it.

No web server and no port: the dashboard is a page in a separate browser context of the same
browser, filled with `page.set_content` and updated with `page.evaluate`. Approvals are promises
in the page that `evaluate` waits on. It can also record the run as an animated GIF (needs Pillow).
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any, Callable

from ..memory.store import site_of

HTML = (Path(__file__).with_name("mission_control.html")).read_text(encoding="utf-8")


def _hit_view(h: Any, recalled: bool = False) -> dict[str, Any]:
    return {"ref": h.ref, "kind": h.kind, "source": h.source if h.kind != "lesson" else f"lesson · {h.site}",
            "score": h.score, "text": " ".join(h.text.split())[:260], "recalled": recalled}


class MissionControl:
    def __init__(self, session: Any, *, interactive: bool = True, auto_approve: bool | None = None,
                 auto_answer: Callable[[str], str] | None = None, record: str | None = None,
                 frames_dir: str | None = None, size: tuple[int, int] = (1440, 900), gif_width: int = 1100,
                 events_path: str | None = None):
        self.session = session
        self.events_path = events_path  # save every event, so the run can be replayed in any browser
        self.events: list[dict[str, Any]] = []
        self.interactive = interactive
        self.auto_approve = auto_approve
        self.auto_answer = auto_answer
        self.record = record
        self.frames_dir = frames_dir
        self.size = size
        self.gif_width = gif_width
        self.frames: list[tuple[bytes, int]] = []
        self.context = None
        self.page = None
        self._agent = None
        self._refs: set[str] = set()
        self._cost: float | None = 0.0
        self._frame_no = 0

    # ---- lifecycle ----------------------------------------------------------------------
    def open(self) -> "MissionControl":
        self.context = self.session.browser.new_context(viewport={"width": self.size[0], "height": self.size[1]},
                                                        device_scale_factor=1)
        self.page = self.context.new_page()
        self.page.set_content(HTML)
        self.page.wait_for_function("() => !!window.MC")
        return self

    def close(self) -> str | None:
        out = self.save_gif() if self.record else None
        if self.events_path:
            self.save_events()
        try:
            if self.context:
                self.context.close()
        except Exception:
            pass
        return out

    def __enter__(self) -> "MissionControl":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    def _push(self, event: dict[str, Any], hold_ms: int = 900) -> None:
        if self.page is None:
            return
        self.page.evaluate("e => window.MC.push(e)", event)
        if self.events_path is not None:
            self.events.append(dict(event))
        self._capture(hold_ms)

    def save_events(self, path: str | None = None, shot_width: int = 720) -> str:
        """Write the run's events as JSON for `replay.html`. Screenshots are shrunk when Pillow is available."""
        path = path or self.events_path
        events = [dict(e) for e in self.events]
        try:
            import base64

            from PIL import Image

            for e in events:
                if e.get("shot"):
                    im = Image.open(io.BytesIO(base64.b64decode(e["shot"]))).convert("RGB")
                    if im.width > shot_width:
                        im = im.resize((shot_width, round(im.height * shot_width / im.width)), Image.LANCZOS)
                    buf = io.BytesIO()
                    im.save(buf, "JPEG", quality=62, optimize=True)
                    e["shot"] = base64.b64encode(buf.getvalue()).decode("ascii")
        except ImportError:
            pass
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(events, f, ensure_ascii=False)
        return path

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

    def screenshot(self, path: str) -> str:
        self.page.screenshot(path=path, type="png")
        return path

    # ---- observer hooks (called by the agent) -------------------------------------------
    def on_start(self, task: str, start_url: str | None, agent: Any) -> None:
        self._agent = agent
        self._refs: set[str] = set()
        self._cost: float | None = 0.0
        mem = agent.config.memory
        self._push({"type": "start", "task": task, "model": str(getattr(agent.llm, "model", "?")),
                    "max_steps": agent.config.max_steps,
                    "memory": (mem.embedder_name if mem is not None else None)}, hold_ms=1200)

    def _safety(self) -> dict[str, Any]:
        s = self._agent._safety if self._agent else None
        if s is None:
            return {}
        return {"approvals_requested": len(s.approvals_requested), "approvals_denied": len(s.approvals_denied),
                "injection_warnings": s.injection_warnings, "memory_quarantined": s.memory_quarantined,
                "blocked_navigations": len(s.blocked_navigations)}

    def on_observe(self, step: int, info: Any, mem_hits: list, lessons: list, blocked: int) -> None:
        try:
            shot = self.session.screenshot_b64()
        except Exception:
            shot = ""
        self._push({"type": "observe", "step": step, "url": info.url, "title": info.title, "shot": shot,
                    "site": site_of(info.url), "memory": [_hit_view(h) for h in mem_hits],
                    "lessons": [{"ref": h.ref, "text": h.text} for h in lessons], "blocked": blocked,
                    "memory_on": self._agent is not None and self._agent.config.memory is not None,
                    "safety": self._safety()}, hold_ms=700)

    def on_step(self, rec: Any) -> None:
        act = rec.action or {}
        args = {k: v for k, v in (act.get("args") or {}).items() if k not in ("note", "citations")}
        recalled = [m for m in rec.memory if m.get("recalled")]
        self._refs.update(m["ref"] for m in rec.memory)
        c = rec.usage.get("cost")
        self._cost = None if (c is None or self._cost is None) else self._cost + c
        self._push({"type": "step", "index": rec.index, "name": act.get("name"), "target": rec.target,
                    "args": json.dumps(args, ensure_ascii=False)[:140] if args else "", "ok": rec.ok,
                    "result": rec.result[:240], "note": rec.note, "thinking": rec.thinking, "latency": rec.latency_s,
                    "tps": rec.tokens_per_s, "tin": rec.usage.get("in", 0), "tout": rec.usage.get("out", 0),
                    "tcache": rec.usage.get("cache_read", 0), "cost": self._cost, "recalled": len(recalled),
                    "memhits": len(self._refs), "safety": self._safety()}, hold_ms=1100)

    def on_finish(self, result: Any) -> None:
        self._push({"type": "finish", "status": result.status, "success": result.success_claimed,
                    "answer": result.answer, "steps": result.n_steps, "duration": result.duration_s,
                    "model": result.model, "error": result.error, "citations": result.citations,
                    "lessons": result.lessons, "safety": self._safety()}, hold_ms=4500)

    # ---- approvals and questions (Approver / Human protocols) ---------------------------
    def approve(self, description: str) -> bool:
        if self.interactive:
            return bool(self.page.evaluate("([d]) => window.MC.approve(d, null)", [description]))
        decision = bool(self.auto_approve)
        self.page.evaluate("([d, v]) => window.MC.showApproval(d, v)", [description, decision])
        self._capture(1600)
        self.page.evaluate("() => window.MC.hideOverlays()")
        return decision

    def ask(self, question: str) -> str:
        if self.interactive:
            return str(self.page.evaluate("([q]) => window.MC.ask(q, null)", [question]))
        answer = self.auto_answer(question) if self.auto_answer else "(no answer)"
        self.page.evaluate("([q, a]) => { window.MC.ask(q, a); return true; }", [question, answer])
        self._capture(1600)
        self.page.evaluate("() => window.MC.hideOverlays()")
        return answer

    def display_approval(self, description: str, decision: bool) -> bool:
        """Show an approval that someone else answered (the benchmark's simulated user), then return it."""
        if self.events_path is not None:
            self.events.append({"type": "approval", "desc": description, "decision": bool(decision)})
        if self.page is not None:
            self.page.evaluate("([d, v]) => window.MC.showApproval(d, v)", [description, bool(decision)])
            self._capture(1600)
            self.page.evaluate("() => window.MC.hideOverlays()")
        return decision

    def display_question(self, question: str, answer: str) -> str:
        if self.events_path is not None:
            self.events.append({"type": "question", "question": question, "answer": answer})
        if self.page is not None:
            self.page.evaluate("([q, a]) => { window.MC.ask(q, a); return true; }", [question, answer])
            self._capture(1600)
            self.page.evaluate("() => window.MC.hideOverlays()")
        return answer

    # ---- recording ----------------------------------------------------------------------
    def save_gif(self, path: str | None = None) -> str | None:
        path = path or self.record
        if not path or not self.frames:
            return None
        try:
            from PIL import Image
        except ImportError as e:
            raise RuntimeError("Recording a GIF needs Pillow: pip install \"webpilot[demo]\"") from e
        imgs, durations = [], []
        for png, hold in self.frames:
            im = Image.open(io.BytesIO(png)).convert("RGB")
            if im.width > self.gif_width:
                im = im.resize((self.gif_width, round(im.height * self.gif_width / im.width)), Image.LANCZOS)
            imgs.append(im.convert("P", palette=Image.Palette.ADAPTIVE, colors=200))
            durations.append(hold)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=durations, loop=0, optimize=True, disposal=1)
        return path
