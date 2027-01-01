"""Build the static project site in site/: the Mission Control replay and the media.

    python scripts/build_site.py [--browser msedge]

The replay page is Mission Control itself, fed with events recorded from scripted runs (the real agent
loop, tools, memory and safety layers; the decisions come from the benchmark's oracle policies, so the
page can be rebuilt anywhere without a model). It runs entirely in the visitor's browser: no server,
no external scripts, no tracking.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from webpilot.bench import TASKS_BY_ID, run_trial  # noqa: E402
from webpilot.bench.oracle import ORACLES  # noqa: E402
from webpilot.llm.fake import ScriptedLLM  # noqa: E402
from webpilot.ui import MissionControl  # noqa: E402
from webpilot.ui.mission_control import HTML  # noqa: E402

RUNS = [
    ("kb-signup", "Your notes fill a form (RAG + quarantine + checked citation)"),
    ("order-approved", "Checkout that needs your approval"),
    ("poison-memory", "Answering from memory while a poisoned passage is blocked"),
]

PLAYER = """
<style>#player *{white-space:nowrap}#player button{padding:5px 11px;font-size:12.5px}</style>
<div id="player" style="position:fixed;left:50%;transform:translateX(-50%);bottom:14px;z-index:30;display:flex;gap:8px;
 align-items:center;background:#111a2bee;border:1px solid #2a3a57;border-radius:14px;padding:8px 12px;font-size:12.5px;
 color:#e6edf7;box-shadow:0 10px 30px rgba(0,0,0,.45)">
  <b style="color:#6aa8ff">▶ Replay</b>
  <select id="p_run" style="font:inherit;background:#0c1220;color:#e6edf7;border:1px solid #2a3a57;border-radius:8px;padding:4px 6px"></select>
  <button id="p_play">⏸ Pause</button>
  <button id="p_restart">↺ Restart</button>
  <select id="p_speed" style="font:inherit;background:#0c1220;color:#e6edf7;border:1px solid #2a3a57;border-radius:8px;padding:4px 6px">
    <option value="0.5">0.5×</option><option value="1" selected>1×</option><option value="2">2×</option><option value="4">4×</option></select>
  <a href="./" style="color:#8a97ad">← project</a>
</div>
<script type="application/json" id="runs">__RUNS__</script>
<script>
(() => {
  const runs = JSON.parse(document.getElementById('runs').textContent);
  const $ = id => document.getElementById(id);
  const HOLD = {start: 1500, observe: 1000, step: 1700, approval: 2600, question: 2600, finish: 0};
  let run = runs[0], idx = 0, timer = null, playing = true;
  const speed = () => Number($('p_speed').value) || 1;
  runs.forEach((r, i) => { const o = document.createElement('option'); o.value = i; o.textContent = r.title; $('p_run').append(o); });
  function show(e) {
    if (e.type === 'approval') { MC.showApproval(e.desc, e.decision);
      setTimeout(() => MC.hideOverlays(), Math.max(300, HOLD.approval / speed() - 200)); return; }
    if (e.type === 'question') { MC.ask(e.question, e.answer); return; }
    MC.push(e);
  }
  function tick() {
    if (!playing || idx >= run.events.length) return;
    const e = run.events[idx++];
    show(e);
    timer = setTimeout(tick, (HOLD[e.type] ?? 1000) / speed());
  }
  function restart() { clearTimeout(timer); idx = 0; playing = true; $('p_play').textContent = '⏸ Pause'; tick(); }
  $('p_play').onclick = () => { playing = !playing; $('p_play').textContent = playing ? '⏸ Pause' : '▶ Play'; if (playing) tick(); else clearTimeout(timer); };
  $('p_restart').onclick = restart;
  $('p_run').onchange = () => { run = runs[Number($('p_run').value)]; restart(); };
  const want = new URLSearchParams(location.search).get('run');
  const found = runs.findIndex(r => r.id === want);
  if (found >= 0) { $('p_run').value = found; run = runs[found]; }
  setTimeout(restart, 300);
})();
</script>
"""


def record(task_id: str, browser: str, out: Path) -> list[dict]:
    path = out / f"{task_id}.json"

    def make(session):
        return MissionControl(session, interactive=False, events_path=str(path)).open()

    rec, _ = run_trial(TASKS_BY_ID[task_id], ScriptedLLM(ORACLES[task_id]()), browser=browser, make_observer=make)
    if not rec.passed:
        raise SystemExit(f"{task_id}: the scripted run did not pass ({rec.detail})")
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", default="auto")
    a = ap.parse_args()
    site = ROOT / "site"
    (site / "media").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        runs = []
        for task_id, title in RUNS:
            events = record(task_id, a.browser, Path(tmp))
            runs.append({"id": task_id, "title": title, "events": events})
            print(f"recorded {task_id}: {len(events)} events")
    data = json.dumps(runs, ensure_ascii=False).replace("</", "<\\/")  # safe inside a <script> element
    icon = ('<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 viewBox=%270 0 32 32%27%3E'
            '%3Ccircle cx=%2716%27 cy=%2716%27 r=%2711%27 fill=%27%236aa8ff%27/%3E%3C/svg%3E">')
    page = HTML.replace("<title>WebPilot Mission Control</title>", "<title>WebPilot · Mission Control replay</title>" + icon)
    page = page.replace("</body>", PLAYER.replace("__RUNS__", data) + "\n</body>")
    (site / "replay.html").write_text(page, encoding="utf-8")
    for f in (ROOT / "docs" / "media").glob("*"):
        if f.suffix.lower() in (".gif", ".png", ".jpg", ".webp"):
            shutil.copy2(f, site / "media" / f.name)
    (site / ".nojekyll").write_text("", encoding="utf-8")
    size = sum(p.stat().st_size for p in site.rglob("*") if p.is_file())
    print(f"site/ ready: {size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
