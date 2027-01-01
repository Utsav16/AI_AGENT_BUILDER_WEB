"""A log of missions (every task the agent ran), kept in the memory database for briefings and the Deck."""

from __future__ import annotations

import json
import time
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS missions(
  id INTEGER PRIMARY KEY, text TEXT NOT NULL, intent TEXT NOT NULL DEFAULT 'run', status TEXT NOT NULL,
  answer TEXT NOT NULL DEFAULT '', started REAL NOT NULL, finished REAL NOT NULL DEFAULT 0, steps INTEGER NOT NULL DEFAULT 0,
  model_calls INTEGER NOT NULL DEFAULT 0, skill_id INTEGER, model TEXT NOT NULL DEFAULT '', details TEXT NOT NULL DEFAULT '{}');
"""


class MissionLog:
    def __init__(self, memory: Any):
        self.db = memory.db
        self.db.executescript(SCHEMA)

    def record(self, text: str, result: Any = None, intent: str = "run", started: float | None = None,
               answer: str = "", status: str = "") -> int:
        now = time.time()
        details: dict[str, Any] = {}
        if result is not None:
            details = {"citations": result.citations, "lessons": result.lessons, "skill": result.skill,
                       "skill_learned": result.skill_learned, "safety": result.safety.to_dict(),
                       "duration_s": result.duration_s, "error": result.error}
        cur = self.db.execute(
            "INSERT INTO missions(text, intent, status, answer, started, finished, steps, model_calls, skill_id, model, details) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (text, intent, status or (result.status if result is not None else "done"),
             answer or (result.answer if result is not None else ""), started or now, now,
             result.n_steps if result is not None else 0, result.model_calls if result is not None else 0,
             (result.skill or {}).get("id") if result is not None else None,
             result.model if result is not None else "", json.dumps(details, default=str)))
        self.db.commit()
        return cur.lastrowid

    def recent(self, limit: int = 20, since: float = 0) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM missions WHERE started>=? ORDER BY id DESC LIMIT ?", (since, limit))
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d["details"] or "{}")
            out.append(d)
        return out
