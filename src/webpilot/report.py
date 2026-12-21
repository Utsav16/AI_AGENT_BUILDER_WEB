"""Render a trajectory (JSON lines) as a self-contained HTML page. Everything is escaped."""

from __future__ import annotations

import html
import json
import os

from .agent.trajectory import read_trajectory

CSS = """body{font-family:system-ui,Segoe UI,sans-serif;margin:24px;color:#191919;max-width:1100px}
h1{font-size:20px}table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #e4e4e4;padding:6px 8px;vertical-align:top;text-align:left;font-size:13px}
.ok{color:#008a17}.bad{color:#ec4647}.meta{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;font-size:13px;margin:12px 0}
pre{white-space:pre-wrap;font-size:12px;background:#f6f6f6;padding:8px;border-radius:6px;max-height:420px;overflow:auto}
.note{color:#555}.pill{display:inline-block;padding:1px 8px;border-radius:10px;background:#eef3fb;font-size:12px}"""


def render_html(path: str) -> str:
    recs = read_trajectory(path)
    run = next((r for r in recs if r["type"] == "run"), {})
    res = next((r for r in recs if r["type"] == "result"), {})
    steps = [r for r in recs if r["type"] == "step"]
    e = html.escape
    meta = [("Task", run.get("task", "")), ("Start URL", run.get("start_url") or ""), ("Model", run.get("model", "")),
            ("Status", res.get("status", "")), ("Claimed success", str(res.get("success_claimed", ""))),
            ("Answer", res.get("answer", "")), ("Steps", str(res.get("steps", len(steps)))),
            ("Duration", f"{res.get('duration_s', '')} s"), ("Usage", json.dumps(res.get("usage", {}))),
            ("Safety", json.dumps(res.get("safety", {}))), ("Judge", json.dumps(res.get("judgement")))]
    rows = []
    folder = os.path.dirname(path)
    for s in steps:
        act = s.get("action") or {}
        args = {k: v for k, v in (act.get("args") or {}).items() if k != "note"}
        shot = f"step_{s['index']:02d}.jpg"
        img = f'<br><img src="{e(shot)}" width="320" alt="screenshot">' if os.path.exists(os.path.join(folder, shot)) else ""
        rows.append(
            f"<tr><td>{s['index']}</td><td><span class='pill'>{e(act.get('name', '-'))}</span><br>{e(json.dumps(args, ensure_ascii=False))}</td>"
            f"<td class='{'ok' if s.get('ok') else 'bad'}'>{e(s.get('result', ''))}<div class='note'>{e(s.get('note', ''))}</div></td>"
            f"<td>{e(s.get('url', ''))}{img}</td>"
            f"<td><details><summary>{s.get('observation_chars', 0)} chars</summary><pre>{e(s.get('observation', ''))}</pre></details></td></tr>")
    meta_html = "".join(f"<b>{e(k)}</b><span>{e(v)}</span>" for k, v in meta)
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>WebPilot run</title><style>{CSS}</style></head>"
            f"<body><h1>WebPilot run</h1><div class='meta'>{meta_html}</div>"
            f"<table><thead><tr><th>#</th><th>Action</th><th>Result and note</th><th>Page</th><th>What the model saw</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></body></html>")


def write_report(path: str, out: str | None = None) -> str:
    out = out or os.path.join(os.path.dirname(path), "report.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(render_html(path))
    return out
