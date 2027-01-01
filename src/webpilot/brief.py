"""The briefing: what happened since you last looked, in a few sentences you can also hear.

`webpilot brief --say` speaks it with the voice already on your computer (Windows: System.Speech,
macOS: say, Linux: espeak or spd-say if installed). Nothing is sent anywhere.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
from typing import Any

from .missions import MissionLog
from .skills import SkillStore
from .watch import WatchStore

STATE_KEY = "last_brief"


def _last_brief(memory: Any) -> float:
    memory.db.execute("CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT)")
    r = memory.db.execute("SELECT value FROM kv WHERE key=?", (STATE_KEY,)).fetchone()
    return float(r[0]) if r else 0.0


def _mark(memory: Any, t: float) -> None:
    memory.db.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?,?)", (STATE_KEY, str(t)))
    memory.db.commit()


def briefing(memory: Any, since: float | None = None, mark: bool = True) -> dict[str, Any]:
    since = _last_brief(memory) if since is None else since
    now = time.time()
    ws = WatchStore(memory)
    alerts = ws.alerts(since=since)
    watchers = ws.all()
    skills = SkillStore(memory).all()
    missions = MissionLog(memory).recent(limit=50, since=since)
    new_skills = [s for s in skills if s.created >= since]
    lessons = memory.db.execute("SELECT COUNT(*) FROM chunks WHERE kind='lesson' AND created>=?", (since,)).fetchone()[0]
    st = memory.stats()
    parts: list[str] = []
    if alerts:
        parts.append(f"{len(alerts)} alert{'s' if len(alerts) > 1 else ''}: " + "; ".join(a["message"] for a in alerts[:3]) + ".")
    elif watchers:
        parts.append(f"No alerts. {len(watchers)} watcher{'s' if len(watchers) > 1 else ''} running" + (
            ": " + "; ".join(f"{w.name} at {w.last_display}" for w in watchers if w.last_display)[:240] if any(
                w.last_display for w in watchers) else "") + ".")
    if missions:
        done = sum(1 for m in missions if m["status"] == "finished")
        parts.append(f"{len(missions)} task{'s' if len(missions) > 1 else ''} run, {done} finished.")
        last = next((m for m in missions if m["answer"]), None)
        if last:
            parts.append(f"Latest answer: {last['answer'][:160]}")
    if new_skills:
        def short(t: str) -> str:
            t = re.sub(r"\{p\d+\}", "…", t).split(",")[0].strip().rstrip(".")
            return t if len(t) <= 72 else t[:70].rsplit(" ", 1)[0] + "…"
        parts.append(f"Learned {len(new_skills)} new skill{'s' if len(new_skills) > 1 else ''}: "
                     + "; ".join(f"“{short(s.template)}”" for s in new_skills[:2]) + ".")
    reused = sum(s.uses for s in skills)
    if reused:
        parts.append(f"Skills have been reused {reused} time{'s' if reused > 1 else ''}.")
    if lessons:
        parts.append(f"{lessons} new lesson{'s' if lessons > 1 else ''} written.")
    if not parts:
        parts.append("Nothing new since the last briefing.")
    parts.append(f"Memory holds {st['doc']} document, {st['page']} page and {st['fact']} fact passages; "
                 f"{st['quarantined']} quarantined.")
    if mark:
        _mark(memory, now)
    return {"text": " ".join(parts), "alerts": alerts, "watchers": [w.to_dict() for w in watchers],
            "missions": missions, "new_skills": [s.to_dict() for s in new_skills], "since": since, "time": now}


def speak(text: str) -> str:
    """Speak with the computer's own voice. Returns what was used, or '' if no voice is available."""
    if sys.platform == "win32":
        cmd = ["powershell", "-NoProfile", "-Command",
               "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
               "$s.Speak([Console]::In.ReadToEnd())"]
        engine = "Windows System.Speech"
    elif sys.platform == "darwin":
        cmd, engine = ["say"], "macOS say"
    else:
        tool = shutil.which("espeak") or shutil.which("spd-say")
        if not tool:
            return ""
        cmd, engine = [tool], tool
    try:
        if cmd[0] in ("say",) or cmd[0].endswith(("espeak", "spd-say")):
            subprocess.run(cmd + [text], timeout=120, check=False)
        else:  # the text goes through stdin, never through the command line
            subprocess.run(cmd, input=text, text=True, timeout=120, check=False)
        return engine
    except (OSError, subprocess.SubprocessError):
        return ""
