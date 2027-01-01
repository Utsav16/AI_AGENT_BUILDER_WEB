"""Build the project site in site/ (published to GitHub Pages from the gh-pages branch).

    python scripts/build_site.py [--browser msedge] [--deck-events runs/deck-real.json]

- index.html: the project page, from site/src/index.html. Figures are static SVG drawn here from
  measured data (no scripts on the page): the skill experiment (runs/skills-on, runs/skills-off),
  the poisoning measurement (site/data/poison.json) and the watcher scenario (the demo shop's prices).
- replay.html: the Deck itself, replaying a recorded session in the visitor's browser. A scripted
  session is recorded here; pass --deck-events to replay a real one instead.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SITE = ROOT / "site"
REPO = "https://github.com/Utsav16/AI_AGENT_BUILDER_WEB"

P = {"page": "#f4f1ea", "surface": "#fbfaf6", "ink": "#16150f", "ink2": "#5e5a4f", "rule": "#e3ddd0",
     "axis": "#c9c2b1", "accent": "#d4500f", "accent_text": "#b23a0a", "muted": "#b7b1a3", "critical": "#dc3c3d"}
E = html.escape


# ---- figures (static SVG) ---------------------------------------------------------------------

def nice_step(span: float, target: int = 5) -> float:
    raw = span / max(1, target)
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    return next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)


def bar_path(x0: float, y: float, x1: float, h: float, r: float = 4) -> str:
    """A horizontal bar: square at the baseline, 4px rounded at the data end."""
    r = max(0.0, min(r, h / 2, x1 - x0))
    return (f"M{x0:.1f},{y:.1f} H{x1 - r:.1f} Q{x1:.1f},{y:.1f} {x1:.1f},{y + r:.1f} V{y + h - r:.1f} "
            f"Q{x1:.1f},{y + h:.1f} {x1 - r:.1f},{y + h:.1f} H{x0:.1f} Z")


def hbars(rows: list[dict], series: list[dict], fmt, title: str, unit: str, width: int = 720, label_w: int = 250,
          bar_h: int = 14, gap: int = 2, group_gap: int = 18) -> str:
    """Horizontal bars, one group per row and one bar per series; values at the tips; hover titles."""
    vmax = max([r["values"].get(s["key"]) or 0 for r in rows for s in series] + [1])
    step = nice_step(vmax)
    top = math.ceil(vmax / step) * step
    plot_w = width - label_w - 80
    x = lambda v: label_w + (v / top) * plot_w  # noqa: E731
    legend_h = 26 if len(series) > 1 else 0
    group_h = len(series) * bar_h + (len(series) - 1) * gap
    height = legend_h + len(rows) * (group_h + group_gap) + 30
    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{E(title)}" '
           f'font-family="system-ui,-apple-system,Segoe UI,sans-serif">']
    if len(series) > 1:
        lx = label_w
        for s in series:
            out.append(f'<rect x="{lx}" y="4" width="11" height="11" rx="2" fill="{s["color"]}"/>'
                       f'<text x="{lx + 17}" y="14" font-size="12.5" fill="{P["ink2"]}">{E(s["name"])}</text>')
            lx += 30 + 7.0 * len(s["name"])
    y0 = legend_h + 4
    plot_bottom = height - 24
    t = 0.0
    while t <= top + 1e-9:
        gx = x(t)
        out.append(f'<line x1="{gx:.1f}" x2="{gx:.1f}" y1="{y0 - 4}" y2="{plot_bottom}" stroke="{P["rule"]}" stroke-width="1"/>'
                   f'<text x="{gx:.1f}" y="{plot_bottom + 15}" font-size="11" fill="{P["ink2"]}" text-anchor="middle" '
                   f'style="font-variant-numeric:tabular-nums">{fmt(t, axis=True)}</text>')
        t += step
    out.append(f'<line x1="{label_w}" x2="{label_w}" y1="{y0 - 4}" y2="{plot_bottom}" stroke="{P["axis"]}" stroke-width="1"/>')
    y = y0
    for r in rows:
        out.append(f'<text x="{label_w - 12}" y="{y + group_h / 2 + 4:.1f}" font-size="13" fill="{P["ink"]}" '
                   f'text-anchor="end">{E(r["label"])}</text>')
        for i, s in enumerate(series):
            v = r["values"].get(s["key"])
            by = y + i * (bar_h + gap)
            if v is None:
                continue
            x1 = max(x(v), label_w + 1.5)
            out.append(f'<path d="{bar_path(label_w, by, x1, bar_h)}" fill="{s["color"]}"><title>{E(r["label"])} · '
                       f'{E(s["name"])}: {E(fmt(v))}{E(unit)}</title></path>'
                       f'<text x="{x1 + 6:.1f}" y="{by + bar_h - 3}" font-size="12" fill="{P["ink"]}" '
                       f'style="font-variant-numeric:tabular-nums">{E(fmt(v))}</text>')
        y += group_h + group_gap
    out.append("</svg>")
    return "".join(out)


def line_chart(points: list[tuple[str, float]], threshold: float, alerts: set[int], title: str,
               width: int = 720, height: int = 250) -> str:
    left, right, top_pad, bottom = 52, 150, 22, 34
    vals = [v for _, v in points] + [threshold]
    lo, hi = math.floor(min(vals) - 1), math.ceil(max(vals) + 1)
    x = lambda i: left + i * (width - left - right) / (len(points) - 1)  # noqa: E731
    y = lambda v: top_pad + (hi - v) * (height - top_pad - bottom) / (hi - lo)  # noqa: E731
    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{E(title)}" '
           f'font-family="system-ui,-apple-system,Segoe UI,sans-serif">']
    step = nice_step(hi - lo, 4)
    t = math.ceil(lo / step) * step
    while t <= hi:
        out.append(f'<line x1="{left}" x2="{width - right}" y1="{y(t):.1f}" y2="{y(t):.1f}" stroke="{P["rule"]}"/>'
                   f'<text x="{left - 8}" y="{y(t) + 4:.1f}" font-size="11" fill="{P["ink2"]}" text-anchor="end" '
                   f'style="font-variant-numeric:tabular-nums">${t:.0f}</text>')
        t += step
    out.append(f'<line x1="{left}" x2="{width - right}" y1="{y(threshold):.1f}" y2="{y(threshold):.1f}" '
               f'stroke="{P["ink2"]}" stroke-width="1.5" stroke-dasharray="6 4"/>'
               f'<text x="{width - right + 8}" y="{y(threshold) + 4:.1f}" font-size="12" fill="{P["ink2"]}">alert below '
               f'${threshold:.2f}</text>')
    pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, (_, v) in enumerate(points))
    out.append(f'<polyline points="{pts}" fill="none" stroke="{P["accent"]}" stroke-width="2" stroke-linejoin="round" '
               f'stroke-linecap="round"/>')
    for i, (lab, v) in enumerate(points):
        out.append(f'<text x="{x(i):.1f}" y="{height - 12}" font-size="11" fill="{P["ink2"]}" text-anchor="middle">{E(lab)}</text>')
        hit = i in alerts
        out.append(f'<g><circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="{5 if hit else 4}" fill="{P["accent"] if hit else P["surface"]}" '
                   f'stroke="{P["accent"]}" stroke-width="2"/><circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="12" fill="transparent">'
                   f'<title>{E(lab)}: ${v:.2f}{" · alert" if hit else ""}</title></circle></g>')
        if hit or i in (0, len(points) - 1):
            out.append(f'<text x="{x(i):.1f}" y="{y(v) - 11:.1f}" font-size="12" fill="{P["ink"]}" text-anchor="middle" '
                       f'style="font-variant-numeric:tabular-nums">${v:.2f}{" · alert" if hit else ""}</text>')
    out.append("</svg>")
    return "".join(out)


def table_view(headers: list[str], rows: list[list], caption: str = "Table view") -> str:
    th = "".join(f"<th>{E(h)}</th>" for h in headers)
    trs = "".join("<tr>" + "".join(f"<td>{E(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return (f'<details class="tv"><summary>{E(caption)}</summary><table><thead><tr>{th}</tr></thead>'
            f'<tbody>{trs}</tbody></table></details>')


# ---- data -------------------------------------------------------------------------------------

def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def export_svg(name: str, svg: str) -> None:
    """Standalone copy of a figure for the README (docs/media), on the paper surface."""
    body = svg.replace("<svg ", f'<svg xmlns="http://www.w3.org/2000/svg" style="background:{P["surface"]}" ', 1)
    (ROOT / "docs" / "media" / name).write_text(body, encoding="utf-8")


def skill_figures() -> tuple[str, dict]:
    on, off = load(ROOT / "runs/skills-on/curve.json"), load(ROOT / "runs/skills-off/curve.json")
    if not (on and off):
        return "", {}
    names = {"cheapest-mouse": "1. Wireless mouse (learns)", "cheapest-bottle": "2. Water bottle",
             "cheapest-keyboard": "3. Wireless keyboard"}
    rows_c, rows_t, table = [], [], []
    off_by = {r["task"]: r for r in off["rows"]}
    # task 1 is the learning run: with or without skills it runs under the same condition (no skill exists yet),
    # so when the skills-off arm skipped it, the same run stands for both
    pairs = [(off_by.get(b["task"]) or (b if i == 0 else None), b) for i, b in enumerate(on["rows"])]
    pairs = [(a, b) for a, b in pairs if a is not None]
    for a, b in pairs:
        lab = names.get(a["task"], a["task"])
        rows_c.append({"label": lab, "values": {"off": a["model_calls"], "on": b["model_calls"]}})
        rows_t.append({"label": lab, "values": {"off": round(a["duration_s"] / 60, 2), "on": round(b["duration_s"] / 60, 2)}})
        table.append([lab, a["model_calls"], b["model_calls"], f"{a['duration_s']:.0f} s", f"{b['duration_s']:.0f} s",
                      "pass" if a["passed"] else "fail", "pass" if b["passed"] else "fail"])
    series = [{"key": "off", "name": "Skills off", "color": P["muted"]},
              {"key": "on", "name": "Skills on", "color": P["accent"]}]
    fig_calls = hbars(rows_c, series, lambda v, axis=False: f"{v:.0f}", "Model calls per task", " model calls")
    fig_time = hbars(rows_t, series, lambda v, axis=False: (f"{v:g}" if axis else f"{v:.1f} min"), "Minutes per task", "")
    export_svg("fig-skills-calls.svg", fig_calls)
    export_svg("fig-skills-time.svg", fig_time)
    reuse = pairs[1:]
    rep_off = sum(a["duration_s"] for a, _ in reuse)
    rep_on = sum(b["duration_s"] for _, b in reuse)
    stats = {"speedup": rep_off / rep_on if rep_on else 0,
             "calls_off": sum(a["model_calls"] for a, _ in reuse),
             "calls_on": sum(b["model_calls"] for _, b in reuse),
             "replayed": sum(b["skill_steps"] for _, b in reuse),
             "passed_on": sum(b["passed"] for _, b in pairs), "passed_off": sum(a["passed"] for a, _ in pairs),
             "n": len(pairs), "min_on": rep_on / 60, "min_off": rep_off / 60}
    html_ = (f'<figure><div class="fig">{fig_calls}</div><figcaption><b>Fig. 3</b> Model calls per task, real '
             f'Qwen3-4B on a laptop CPU. With skills on, task 1 is compiled into a skill and tasks 2 and 3 replay it.'
             f'</figcaption></figure><figure><div class="fig">{fig_time}</div><figcaption><b>Fig. 4</b> Minutes per '
             f'task, same runs.</figcaption>'
             + table_view(["Task", "Model calls (off)", "Model calls (on)", "Time (off)", "Time (on)", "Result (off)",
                           "Result (on)"], table) + "</figure>")
    return html_, stats


def poison_figure() -> str:
    d = load(SITE / "data/poison.json")
    rows = [{"label": r["label"], "values": {"p" if r["poison"] else "c": r["cosine"]}} for r in d["rows"]]
    series = [{"key": "p", "name": "Planted instruction (quarantined)", "color": P["accent"]},
              {"key": "c", "name": "Ordinary passage", "color": P["muted"]}]
    fig = hbars(rows, series, lambda v, axis=False: f"{v:.2f}" if not axis else f"{v:.1f}",
                "Similarity to the sign-up task", "", label_w=340, bar_h=13, gap=0, group_gap=9)
    export_svg("fig-poison.svg", fig)
    return (f'<figure><div class="fig">{fig}</div><figcaption><b>Fig. 2</b> Cosine similarity between the task '
            f'"{E(d["task"])}" and each passage in memory, measured with {E(d["embedder"])}. The planted paragraph '
            f'outranks your own profile.</figcaption>'
            + table_view(["Passage", "Cosine", "Planted"],
                         [[r["label"], r["cosine"], "yes" if r["poison"] else ""] for r in d["rows"]]) + "</figure>")


def watch_figure() -> str:
    from webpilot.bench.web import PRICE_SCHEDULE

    prices = PRICE_SCHEDULE["p11"]
    pts = [(f"day {i}", v) for i, v in enumerate(prices)]
    alerts = {i for i, v in enumerate(prices) if v < 25 and (i == 0 or prices[i - 1] >= 25)}
    fig = line_chart(pts, 25.0, alerts, "Laptop Stand price over five days")
    export_svg("fig-watch.svg", fig)
    return (f'<figure><div class="fig">{fig}</div><figcaption><b>Fig. 5</b> A watcher on the demo shop: "tell me when '
            f'the Laptop Stand drops below $25". Five checks, no model calls, about 0.3 s each. It alerts when the '
            f'price crosses the line, not on every check below it.</figcaption>'
            + table_view(["Day", "Price", "Alert"], [[lab, f"${v:.2f}", "yes" if i in alerts else ""]
                                                     for i, (lab, v) in enumerate(pts)]) + "</figure>")


# ---- the Deck replay --------------------------------------------------------------------------

PLAYER = """
<style>#player *{white-space:nowrap}#player button{font:600 10.5px/1 var(--mono);letter-spacing:.12em;padding:7px 10px;
border:1px solid var(--rule-2);background:transparent;color:var(--ink-2);border-radius:2px;cursor:pointer}
#player button:hover{color:var(--ink)}</style>
<div id="player" style="position:fixed;left:50%;transform:translateX(-50%);top:7px;z-index:30;display:flex;gap:8px;
 align-items:center;background:#171613;border:1px solid #3d3a33;border-radius:2px;padding:5px 8px;font:12px var(--mono);color:#9a9486">
  <span style="color:#ff7a2e;font-weight:600;letter-spacing:.12em">REPLAY</span>
  <span id="p_label"></span>
  <button id="p_play">PAUSE</button><button id="p_restart">RESTART</button>
  <select id="p_speed" style="font:inherit;background:#0f0e0c;color:#ece7dc;border:1px solid #3d3a33;padding:4px">
    <option value="1">1x</option><option value="2" selected>2x</option><option value="4">4x</option></select>
  <a href="./" style="color:#9a9486">project page</a>
</div>
<script>
(() => {
  const data = JSON.parse(document.getElementById('replay-data').textContent);
  const $ = id => document.getElementById(id);
  $('p_label').textContent = data.label;
  let i = 0, timer = null, playing = true;
  const speed = () => Number($('p_speed').value) || 1;
  function reset() { $('log').replaceChildren(); $('tape').replaceChildren(); }
  function tick() {
    if (!playing || i >= data.events.length) return;
    const e = data.events[i++];
    if (e.type === '_approval') Deck.showApproval(e.desc, e.kind, e.decision == null ? true : e.decision);
    else Deck.push(e);
    timer = setTimeout(tick, Math.max(250, e._hold || 1000) / speed());
  }
  function restart() { clearTimeout(timer); i = 0; playing = true; $('p_play').textContent = 'PAUSE'; reset(); tick(); }
  $('p_play').onclick = () => { playing = !playing; $('p_play').textContent = playing ? 'PAUSE' : 'PLAY'; if (playing) tick(); else clearTimeout(timer); };
  $('p_restart').onclick = restart;
  setTimeout(restart, 400);
})();
</script>
"""


def deck_replay(events_file: Path | None, browser: str, label: str) -> str:
    from webpilot.deck.app import HTML as DECK

    if events_file is None:
        from webpilot.deck.app import Deck
        from webpilot.deck.oracle import DemoPilot
        from webpilot.memory import Memory

        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp) / "events.json"
            deck = Deck(memory=Memory(str(Path(tmp) / "m.db")), llm=DemoPilot(), model_label="scripted demo pilot",
                        demo=True, browser=browser, headless=True, voice=False, events_path=str(ev), auto_approve=True)
            deck.open()
            try:
                deck.run(script=[
                    "What do my notes say about newsletters?",
                    "Add the cheapest wireless mouse on DemoShop to my cart, then tell me its name and price",
                    "Add the cheapest water bottle on DemoShop to my cart, then tell me its name and price",
                    "Is the Laptop Stand cheaper on DemoShop or MarketPlace?",
                    "Tell me when the Laptop Stand on DemoShop drops below $25",
                    "::next-day", "::next-day", "Brief me"], pause_ms=50)
            finally:
                deck.close()
            data = json.loads(ev.read_text(encoding="utf-8"))
    else:
        data = json.loads(events_file.read_text(encoding="utf-8"))
    snap = json.dumps(data["snapshot"], ensure_ascii=False).replace("</", "<\\/")
    stub = ("<script>window.deckCall = async (p) => { const S = JSON.parse(document.getElementById('replay-snap').textContent);"
            " if (p.op === 'submit') { setTimeout(() => window.Deck.push({type: 'toast', text: 'This is a recorded session. "
            "Run webpilot deck on your computer to talk to it.'}), 10); return {}; } return S[p.op] || {}; };</script>")
    payload = json.dumps({"label": label, "events": data["events"]}, ensure_ascii=False).replace("</", "<\\/")
    page = DECK.replace("<title>WebPilot Deck</title>", "<title>WebPilot Deck · replay</title>")
    page = page.replace("<script>\n(() => {", f'<script type="application/json" id="replay-snap">{snap}</script>'
                        f'<script type="application/json" id="replay-data">{payload}</script>{stub}<script>\n(() => {{', 1)
    # the window adds your lines as you type; in a replay, each mission event carries the text you typed
    page = page.replace("mission(e) {", "mission(e) { if (e.text) addMsg('you', e.text);", 1)
    page = page.replace("</body>", PLAYER + "\n</body>")
    return page


# ---- the page ---------------------------------------------------------------------------------

def page(figs: dict, stats: dict) -> str:
    tpl = (SITE / "src" / "index.html").read_text(encoding="utf-8")
    repl = {
        "%%FIG_POISON%%": figs["poison"], "%%FIG_WATCH%%": figs["watch"],
        "%%FIG_SKILLS%%": figs["skills"] or '<p class="note">Run scripts/experiments/skill_curve.py to draw this figure.</p>',
        "%%SPEEDUP%%": f"{stats['speedup']:.1f}×" if stats.get("speedup") else "n/a",
        "%%CALLS_OFF%%": str(stats.get("calls_off", "-")), "%%CALLS_ON%%": str(stats.get("calls_on", "-")),
        "%%REPLAYED%%": str(stats.get("replayed", "-")), "%%PASSED_ON%%": str(stats.get("passed_on", "-")),
        "%%PASSED_OFF%%": str(stats.get("passed_off", "-")), "%%N%%": str(stats.get("n", "-")), "%%REPO%%": REPO,
    }
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    return tpl


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", default="auto")
    ap.add_argument("--deck-events", help="replay this recorded Deck session (JSON from `webpilot deck --events`)")
    ap.add_argument("--deck-label", default="scripted demo session")
    a = ap.parse_args()
    (SITE / "media").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "media").mkdir(parents=True, exist_ok=True)
    skills_html, stats = skill_figures()
    figs = {"poison": poison_figure(), "skills": skills_html, "watch": watch_figure()}
    (SITE / "index.html").write_text(page(figs, stats), encoding="utf-8")
    events = Path(a.deck_events) if a.deck_events else None
    (SITE / "replay.html").write_text(deck_replay(events, a.browser, a.deck_label), encoding="utf-8")
    for f in (ROOT / "docs" / "media").glob("*"):
        if f.suffix.lower() in (".gif", ".png", ".jpg", ".webp", ".svg"):
            shutil.copy2(f, SITE / "media" / f.name)
    (SITE / ".nojekyll").write_text("", encoding="utf-8")
    size = sum(p.stat().st_size for p in SITE.rglob("*") if p.is_file() and "src" not in p.parts)
    print(f"site/ ready: {size / 1e6:.1f} MB · skills figure {'yes' if skills_html else 'not yet'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
