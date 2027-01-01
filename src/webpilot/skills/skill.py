"""Compile a successful run into a skill, store skills, and match a new task to one."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

from ..memory.store import site_of
from ..types import RunResult

REPLAYABLE = {"click", "type_text", "select_option", "press_key", "scroll", "go_back", "go_to_url", "type_secret"}
DELEGATED = {"ask_human"}  # kept in the skill, but the model performs them
_TARGET = re.compile(r'^(\S+)\s+"(.*)"$')


@dataclass
class SkillStep:
    tool: str  # a tool name, or "delegate" for a step the model has to do
    role: str = ""
    name: str = ""
    path: str = ""  # URL path where the step was taken, to notice when the page no longer matches
    args: dict[str, Any] = field(default_factory=dict)  # literal arguments (option, key, direction, url, secret_name)
    text: str | None = None  # type_text: literal text or a template such as "{p1}"
    pick: str | None = None  # data-dependent click: the first `role` element whose name contains this param
    hint: str = ""  # what a delegated step is for

    def describe(self) -> str:
        tgt = f"{self.role} '{self.name}'" if self.role else ""
        if self.tool == "delegate":
            return f"(model) {self.hint}"
        if self.pick:
            return f"click the first {self.role} containing {{{self.pick}}}"
        if self.tool == "type_text":
            return f"type {self.text!r} into {tgt}" + (" + Enter" if self.args.get("press_enter") else "")
        if self.tool == "select_option":
            return f"choose '{self.args.get('option')}' in {tgt}"
        if self.tool in ("scroll", "press_key"):
            return f"{self.tool.replace('_', ' ')} {self.args.get('direction') or self.args.get('key')}"
        if self.tool == "go_to_url":
            return f"open {self.args.get('url')}"
        return f"{self.tool.replace('_', ' ')} {tgt}".strip()


@dataclass
class Skill:
    site: str
    title: str  # the task it was learned from
    template: str  # the task with parameter values replaced by {p1}, {p2}…
    params: list[str]
    examples: dict[str, str]  # param -> value seen when it was learned
    steps: list[SkillStep]
    id: int = 0
    uses: int = 0
    successes: int = 0
    failures: int = 0
    active: bool = True
    created: float = 0.0
    last_used: float = 0.0

    @property
    def name(self) -> str:
        return self.template

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["steps_text"] = [s.describe() for s in self.steps]
        return d


def _target(t: str) -> tuple[str, str]:
    m = _TARGET.match(t or "")
    return (m.group(1), m.group(2)) if m else ("", "")


def _ci_replace(text: str, old: str, new: str) -> str:
    return re.sub(re.escape(old), lambda _m: new, text, flags=re.I)


def compile_skill(result: RunResult) -> Skill | None:
    """Turn a successful run into a skill. Returns None when there is nothing worth replaying."""
    if result.status != "finished" or not result.success_claimed or not result.steps:
        return None
    site = site_of(result.steps[0].url)
    if not site:
        return None
    task_l = result.task.lower()
    params: dict[str, str] = {}  # lower-case value -> param name
    examples: dict[str, str] = {}
    for s in result.steps:
        a = (s.action or {}).get("args") or {}
        if s.ok and (s.action or {}).get("name") == "type_text":
            txt = str(a.get("text", "")).strip()
            if len(txt) >= 2 and txt.lower() in task_l and txt.lower() not in params:
                p = f"p{len(params) + 1}"
                params[txt.lower()] = p
                examples[p] = txt
    # a link chosen from results ("Wireless Mouse Silent" for "the cheapest wireless mouse") is data, not UI
    words = re.findall(r"[\w'-]+", task_l)
    for s in result.steps:
        if not s.ok or (s.action or {}).get("name") != "click":
            continue
        role, name = _target(s.target)
        if role != "link" or any(v in name.lower() for v in params):
            continue
        for n in (4, 3, 2):
            gram = next((" ".join(words[i:i + n]) for i in range(len(words) - n + 1)
                         if " ".join(words[i:i + n]) in name.lower()), None)
            if gram:
                p = f"p{len(params) + 1}"
                params[gram] = p
                examples[p] = gram
                break
    steps: list[SkillStep] = []
    for s in result.steps:
        act = s.action or {}
        tool, a = act.get("name"), dict(act.get("args") or {})
        if not s.ok or not tool:
            continue
        if tool not in REPLAYABLE | DELEGATED:
            continue  # finish, recall, remember, read_page, wait: not part of the recipe
        role, name = _target(s.target)
        path = urlparse(s.url).path or "/"
        lit = {k: v for k, v in a.items() if k not in ("note", "citations", "element_id", "text")}
        if tool in DELEGATED:
            steps.append(SkillStep("delegate", role, name, path, hint=f"{tool.replace('_', ' ')}: {a.get('question', '')}"[:160]))
            continue
        if tool == "type_text":
            txt = str(a.get("text", ""))
            if txt.strip().lower() in params:
                steps.append(SkillStep(tool, role, name, path, lit, text="{" + params[txt.strip().lower()] + "}"))
            else:  # typed data that isn't in the task (form data from memory…): never stored, the model fills it
                steps.append(SkillStep("delegate", role, name, path, hint=f"fill {role} '{name}'"))
            continue
        step = SkillStep(tool, role, name, path, lit)
        if tool == "click":
            for val, p in params.items():
                if val in name.lower():
                    step.pick = p  # e.g. the product link chosen from search results
                    break
        steps.append(step)
    if sum(1 for s in steps if s.tool != "delegate") < 2:
        return None
    template = result.task
    for val, p in params.items():
        template = _ci_replace(template, val, "{" + p + "}")
    return Skill(site=site, title=result.task, template=template, params=list(params.values()), examples=examples,
                 steps=steps, created=time.time())


def _literal(s: str) -> str:
    core = r"\s+".join(re.escape(w) for w in s.split())
    return (r"\s*" if s[:1].isspace() else "") + core + (r"\s*" if s[-1:].isspace() else "")


def template_regex(template: str) -> re.Pattern:
    """'Add the cheapest {p1} to the cart.' -> a case-insensitive regex with a named group per parameter."""
    t = template.strip().rstrip(".?! ")
    out, pos = [], 0
    for m in re.finditer(r"\{(p\d+)\}", t):
        out.append(_literal(t[pos:m.start()]))
        out.append(f"(?P<{m.group(1)}>.+?)")
        pos = m.end()
    out.append(_literal(t[pos:]))
    return re.compile(r"^\s*" + "".join(out) + r"[\s.?!]*$", re.I)


SCHEMA = """
CREATE TABLE IF NOT EXISTS skills(
  id INTEGER PRIMARY KEY, site TEXT NOT NULL, title TEXT NOT NULL, template TEXT NOT NULL, params TEXT NOT NULL,
  examples TEXT NOT NULL, steps TEXT NOT NULL, uses INTEGER NOT NULL DEFAULT 0, successes INTEGER NOT NULL DEFAULT 0,
  failures INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, last_used REAL NOT NULL DEFAULT 0,
  UNIQUE(site, template));
"""


class SkillStore:
    """Skills live in the same SQLite file as the memory."""

    def __init__(self, memory):
        self.memory = memory
        self.db = memory.db
        self.db.executescript(SCHEMA)

    def save(self, sk: Skill) -> Skill:
        row = self.db.execute("SELECT id, uses, successes, failures FROM skills WHERE site=? AND template=?",
                              (sk.site, sk.template)).fetchone()
        steps = json.dumps([asdict(s) for s in sk.steps])
        if row:  # the same kind of task again: keep the newest recipe, keep the counters
            self.db.execute("UPDATE skills SET steps=?, title=?, examples=?, active=1 WHERE id=?",
                            (steps, sk.title, json.dumps(sk.examples), row["id"]))
            sk.id = row["id"]
        else:
            cur = self.db.execute("INSERT INTO skills(site, title, template, params, examples, steps, created) "
                                  "VALUES (?,?,?,?,?,?,?)", (sk.site, sk.title, sk.template, json.dumps(sk.params),
                                                             json.dumps(sk.examples), steps, sk.created or time.time()))
            sk.id = cur.lastrowid
        self.db.commit()
        return sk

    @staticmethod
    def _row(r) -> Skill:
        return Skill(site=r["site"], title=r["title"], template=r["template"], params=json.loads(r["params"]),
                     examples=json.loads(r["examples"]), steps=[SkillStep(**s) for s in json.loads(r["steps"])],
                     id=r["id"], uses=r["uses"], successes=r["successes"], failures=r["failures"],
                     active=bool(r["active"]), created=r["created"], last_used=r["last_used"])

    def all(self, site: str | None = None, active_only: bool = False) -> list[Skill]:
        sql, args = "SELECT * FROM skills", []
        where = []
        if site:
            where.append("site=?")
            args.append(site)
        if active_only:
            where.append("active=1")
        if where:
            sql += " WHERE " + " AND ".join(where)
        return [self._row(r) for r in self.db.execute(sql + " ORDER BY successes DESC, id DESC", args)]

    def get(self, skill_id: int) -> Skill | None:
        r = self.db.execute("SELECT * FROM skills WHERE id=?", (skill_id,)).fetchone()
        return self._row(r) if r else None

    def record(self, skill_id: int, success: bool) -> None:
        self.db.execute("UPDATE skills SET uses=uses+1, successes=successes+?, failures=failures+?, last_used=? WHERE id=?",
                        (int(success), int(not success), time.time(), skill_id))
        # a skill that keeps failing is retired; a fresh success compiles a new version of it
        self.db.execute("UPDATE skills SET active=0 WHERE id=? AND failures >= 3 AND failures > successes", (skill_id,))
        self.db.commit()

    def forget(self, skill_id: int | None = None) -> int:
        n = self.db.execute("DELETE FROM skills" + (" WHERE id=?" if skill_id else ""),
                            (skill_id,) if skill_id else ()).rowcount
        self.db.commit()
        return n

    def match(self, task: str, site: str | None = None) -> tuple[Skill, dict[str, str]] | None:
        """Find a skill whose template fits the task and fill its parameters."""
        for sk in self.all(site=site, active_only=True):
            m = template_regex(sk.template).match(task)
            if m:
                values = {p: m.group(p).strip() for p in sk.params}
                if all(values.values()):
                    return sk, values
        return None
