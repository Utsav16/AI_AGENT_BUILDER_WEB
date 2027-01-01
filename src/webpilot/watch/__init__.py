"""Watchers: "tell me when the Laptop Stand drops below $25", checked without a model.

The first check learns where the value lives on the page: with a model, the agent answers the
question and WebPilot finds that answer on the page; without one, the line that best matches the
question's words is used. It then keeps a small extractor (an anchor text plus "the first number
after it"). Every later check reads the page and applies the extractor: no model call, no tokens,
a fraction of a second. If the page changes so much that the anchor disappears, the watcher says so
and, with a model, relearns.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from ..memory.embed import STOP, tokens
from ..memory.store import site_of

NUMBER = re.compile(r"[$€£₹]?\s?\d+(?:,\d{3})*(?:\.\d+)?")
SCHEMA = """
CREATE TABLE IF NOT EXISTS watchers(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, question TEXT NOT NULL, condition TEXT NOT NULL,
  every_min INTEGER NOT NULL DEFAULT 60, extractor TEXT, last_value TEXT, last_display TEXT, last_checked REAL NOT NULL DEFAULT 0,
  checks INTEGER NOT NULL DEFAULT 0, model_checks INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
  created REAL NOT NULL, site TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS watch_values(watcher_id INTEGER NOT NULL, time REAL NOT NULL, value TEXT);
CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY, watcher_id INTEGER NOT NULL, time REAL NOT NULL, value TEXT, previous TEXT,
  message TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 0);
"""


# ---- conditions ------------------------------------------------------------------------------

@dataclass
class Condition:
    op: str  # < <= > >= drops rises changes contains missing
    value: float | str | None = None
    text: str = ""

    def holds(self, value: Any, previous: Any) -> bool:
        if self.op in ("<", "<=", ">", ">=") and isinstance(value, (int, float)) and isinstance(self.value, (int, float)):
            return {"<": value < self.value, "<=": value <= self.value, ">": value > self.value,
                    ">=": value >= self.value}[self.op]
        if self.op == "drops":
            return isinstance(value, (int, float)) and isinstance(previous, (int, float)) and value < previous
        if self.op == "rises":
            return isinstance(value, (int, float)) and isinstance(previous, (int, float)) and value > previous
        if self.op == "changes":
            return previous is not None and value != previous
        if self.op == "contains":
            return isinstance(value, str) and str(self.value).lower() in value.lower()
        if self.op == "missing":
            return isinstance(value, str) and str(self.value).lower() not in value.lower()
        return False


def parse_condition(text: str) -> Condition:
    t = (text or "").strip()
    low = t.lower()
    num = re.search(r"(-?\d+(?:\.\d+)?)", low.replace(",", ""))
    n = float(num.group(1)) if num else None
    if n is not None:
        if re.search(r"<=|at most|no more than", low):
            return Condition("<=", n, t)
        if re.search(r">=|at least|no less than", low):
            return Condition(">=", n, t)
        if re.search(r"<|below|under|less than|cheaper than|drops? (?:below|under|to)|falls? (?:below|under)", low):
            return Condition("<", n, t)
        if re.search(r">|above|over|more than|exceeds?|rises? (?:above|over)", low):
            return Condition(">", n, t)
    if re.search(r"\b(drops?|goes down|falls?|cheaper|decreases?|price cut)\b", low):
        return Condition("drops", None, t)
    if re.search(r"\b(rises?|goes up|increases?)\b", low):
        return Condition("rises", None, t)
    q = re.search(r"""(?:contains?|says?|shows?)\s+["']?([^"']+)["']?""", t, re.I)
    if q:
        return Condition("contains", q.group(1).strip(), t)
    if re.search(r"back in stock|in stock|available", low):
        return Condition("contains", "In stock", t)
    return Condition("changes", None, t or "changes")


# ---- extractors ------------------------------------------------------------------------------

def _to_number(s: str) -> float | None:
    d = re.sub(r"[^\d.\-]", "", s.replace(",", ""))
    try:
        return float(d)
    except ValueError:
        return None


def extract(page_text: str, ex: dict[str, Any]) -> tuple[Any, str] | None:
    """Apply an extractor to page text: (value, display text) or None if the anchor is gone."""
    anchor = ex.get("anchor", "").lower()
    lines = [ln.strip() for ln in (page_text or "").splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        pos = ln.lower().find(anchor)
        if anchor and pos < 0:
            continue
        if ex.get("kind") == "text":
            return ln, ln
        after = ln[pos + len(anchor):] if anchor else ln
        m = NUMBER.search(after) or (NUMBER.search(lines[i + 1]) if i + 1 < len(lines) else None)
        if m:
            v = _to_number(m.group(0))
            if v is not None:
                return v, m.group(0).strip()
    return None


def learn_extractor(page_text: str, question: str, answer: str = "") -> dict[str, Any] | None:
    """Find the line that holds the answer (or best matches the question) and keep its label as the anchor."""
    lines = [ln.strip() for ln in (page_text or "").splitlines() if ln.strip()]
    want = [t for t in tokens(question) if len(t) > 2 and t not in STOP and t not in ("price", "cost", "much")]
    ans = NUMBER.search(answer or "")
    ans_v = _to_number(ans.group(0)) if ans else None
    best, best_score = None, 0.0
    for i, ln in enumerate(lines):
        nums = [_to_number(m.group(0)) for m in NUMBER.finditer(ln)]
        if not nums or nums == [None]:
            continue
        prev = lines[i - 1].lower() if i else ""  # cards put the name on the line above the price
        score = sum(1 for w in want if w in ln.lower()) + 0.9 * sum(1 for w in want if w in prev and w not in ln.lower())
        score += (3 if ans_v is not None and ans_v in nums else 0)
        score += 0.5 if re.search(r"price|total|cost|now|\$|€|£|₹", ln, re.I) else 0
        if score > best_score:
            best, best_score = ln, score
    if not best:
        return None
    m = NUMBER.search(best)
    label = best[:m.start()].strip(" :-|\t")
    if not label:  # a bare number on its own line: anchor on the line before it
        i = lines.index(best)
        label = lines[i - 1] if i else ""
    return {"kind": "number", "anchor": label[-60:]}


def name_for(question: str) -> str:
    """'What is the price of the Laptop Stand?' -> 'Laptop Stand price'."""
    q = (question or "").strip().rstrip("?")
    m = re.match(r"(?i)^(?:what(?:'s| is| are)|how much is|tell me)\s+the\s+(\w+)\s+(?:of|for)\s+(?:the\s+)?(.+)$", q)
    return f"{m.group(2)} {m.group(1)}" if m else q[:48]


# ---- storage ---------------------------------------------------------------------------------

@dataclass
class Watcher:
    name: str
    url: str
    question: str
    condition: str
    every_min: int = 60
    extractor: dict[str, Any] | None = None
    last_value: Any = None
    last_display: str = ""
    last_checked: float = 0.0
    checks: int = 0
    model_checks: int = 0
    active: bool = True
    created: float = field(default_factory=time.time)
    site: str = ""
    id: int = 0

    @property
    def due(self) -> bool:
        return self.active and time.time() - self.last_checked >= self.every_min * 60

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CheckResult:
    watcher: Watcher
    value: Any
    display: str
    previous: Any
    fired: bool
    message: str
    used_model: bool = False
    error: str = ""


class WatchStore:
    def __init__(self, memory: Any):
        self.db = memory.db
        self.db.executescript(SCHEMA)

    @staticmethod
    def _row(r) -> Watcher:
        lv = r["last_value"]
        try:
            lv = json.loads(lv) if lv is not None else None
        except (TypeError, ValueError):
            pass
        return Watcher(name=r["name"], url=r["url"], question=r["question"], condition=r["condition"],
                       every_min=r["every_min"], extractor=json.loads(r["extractor"]) if r["extractor"] else None,
                       last_value=lv, last_display=r["last_display"] or "", last_checked=r["last_checked"],
                       checks=r["checks"], model_checks=r["model_checks"], active=bool(r["active"]),
                       created=r["created"], site=r["site"], id=r["id"])

    def add(self, name: str, url: str, question: str, condition: str, every_min: int = 60,
            extractor: dict | None = None) -> Watcher:
        cur = self.db.execute("INSERT INTO watchers(name, url, question, condition, every_min, extractor, created, site) "
                              "VALUES (?,?,?,?,?,?,?,?)", (name, url, question, condition, every_min,
                                                           json.dumps(extractor) if extractor else None, time.time(),
                                                           site_of(url)))
        self.db.commit()
        return self.get(cur.lastrowid)

    def get(self, wid: int) -> Watcher | None:
        r = self.db.execute("SELECT * FROM watchers WHERE id=?", (wid,)).fetchone()
        return self._row(r) if r else None

    def all(self) -> list[Watcher]:
        return [self._row(r) for r in self.db.execute("SELECT * FROM watchers ORDER BY id")]

    def due(self) -> list[Watcher]:
        return [w for w in self.all() if w.due]

    def save(self, w: Watcher) -> None:
        self.db.execute("UPDATE watchers SET url=?, extractor=?, last_value=?, last_display=?, last_checked=?, checks=?, "
                        "model_checks=?, active=? WHERE id=?",
                        (w.url, json.dumps(w.extractor) if w.extractor else None, json.dumps(w.last_value),
                         w.last_display, w.last_checked, w.checks, w.model_checks, int(w.active), w.id))
        self.db.commit()

    def remove(self, wid: int) -> int:
        n = self.db.execute("DELETE FROM watchers WHERE id=?", (wid,)).rowcount
        self.db.execute("DELETE FROM alerts WHERE watcher_id=?", (wid,))
        self.db.commit()
        return n

    def add_alert(self, w: Watcher, value: Any, previous: Any, message: str) -> None:
        self.db.execute("INSERT INTO alerts(watcher_id, time, value, previous, message) VALUES (?,?,?,?,?)",
                        (w.id, time.time(), json.dumps(value), json.dumps(previous), message))
        self.db.commit()

    def alerts(self, since: float = 0, unseen_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM alerts WHERE time>=?" + (" AND seen=0" if unseen_only else "") + " ORDER BY time DESC"
        return [dict(r) for r in self.db.execute(sql, (since,))]

    def history(self, wid: int, n: int = 24) -> list[tuple[float, Any]]:
        rows = self.db.execute("SELECT time, value FROM watch_values WHERE watcher_id=? ORDER BY time DESC LIMIT ?",
                               (wid, n)).fetchall()
        return [(r[0], json.loads(r[1])) for r in reversed(rows)]

    def mark_seen(self) -> None:
        self.db.execute("UPDATE alerts SET seen=1")
        self.db.commit()


# ---- checking --------------------------------------------------------------------------------

Fetch = Callable[[str], tuple[str, str]]  # url -> (page text, final url)
Learner = Callable[[Watcher], tuple[str, str, str] | None]  # watcher -> (answer, page text, final url)


def _fmt(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


def check(w: Watcher, store: WatchStore, fetch: Fetch, learner: Learner | None = None) -> CheckResult:
    """One check. `fetch` reads a page; `learner` (optional) asks the agent the question the first time."""
    cond = parse_condition(w.condition)
    used_model = False
    if w.extractor is None:
        learned = learner(w) if learner else None
        if learned:
            answer, text, final_url = learned
            used_model = True
            w.url = final_url or w.url
        else:
            text, final_url = fetch(w.url)
            answer = ""
        w.extractor = learn_extractor(text, w.question, answer)
        if cond.op in ("contains", "missing"):
            w.extractor = {"kind": "text", "anchor": (w.extractor or {}).get("anchor", "")}
    else:
        text, _ = fetch(w.url)
    got = extract(text, w.extractor) if w.extractor else None
    if got is None and learner and not used_model:  # the page changed: relearn once with the model
        learned = learner(w)
        if learned:
            answer, text, final_url = learned
            used_model = True
            w.url = final_url or w.url
            w.extractor = learn_extractor(text, w.question, answer)
            got = extract(text, w.extractor) if w.extractor else None
    w.checks += 1
    w.model_checks += int(used_model)
    w.last_checked = time.time()
    if got is None:
        store.save(w)
        return CheckResult(w, None, "", w.last_value, False, f"{w.name}: could not find the value on the page.",
                           used_model, error="value not found")
    value, display = got
    store.db.execute("INSERT INTO watch_values(watcher_id, time, value) VALUES (?,?,?)", (w.id, time.time(), json.dumps(value)))
    previous = w.last_value
    fired = cond.holds(value, previous)
    if fired and cond.op in ("<", "<=", ">", ">=", "contains", "missing") and previous is not None:
        fired = not cond.holds(previous, None)  # alert when the condition becomes true, not on every check
    msg = (f"{w.name}: {display} (was {w.last_display or _fmt(previous)})" if previous is not None else
           f"{w.name}: {display}") + (f" - {cond.text}" if fired else "")
    w.last_value, w.last_display = value, display
    store.save(w)
    if fired:
        store.add_alert(w, value, previous, msg)
    return CheckResult(w, value, display, previous, fired, msg, used_model)


# ---- comparing one item across sites ----------------------------------------------------------

def read_price(page_text: str, subject: str) -> dict[str, Any] | None:
    """The price of `subject` on a listing or product page, plus whether it says it is out of stock."""
    q = f"What is the price of the {subject}?"
    ex = learn_extractor(page_text, q)
    got = extract(page_text, ex) if ex else None
    if not got or subject.lower() not in (ex or {}).get("anchor", "").lower() + " " + page_text.lower()[:20000]:
        return None
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    near = ""
    for i, ln in enumerate(lines):
        if subject.lower() in ln.lower():
            near = " ".join(lines[i:i + 3]).lower()
            break
    return {"value": got[0], "display": got[1], "out_of_stock": "out of stock" in near, "anchor": ex["anchor"]}


def compare(fetch: Fetch, subject: str, urls: list[str], names: dict[str, str] | None = None) -> dict[str, Any]:
    """Read the price of one item on several sites, with no model call. Returns rows and a sentence.

    `names` maps a URL to the shop's name for the sentence; without one, the site's host name is used.
    """
    rows = []
    for url in urls:
        text, final = fetch(url)
        got = read_price(text, subject)
        site = site_of(final or url)
        rows.append({"url": final or url, "site": site, "name": (names or {}).get(url, site),
                     **(got or {"value": None})})
    priced = [r for r in rows if isinstance(r.get("value"), (int, float))]
    avail = [r for r in priced if not r.get("out_of_stock")]
    if not priced:
        return {"rows": rows, "text": f"I couldn't find the {subject} on those pages.", "best": None}
    best = min(avail or priced, key=lambda r: r["value"])
    parts = [f"{r['name']} {r['display']}" + (" (out of stock)" if r.get("out_of_stock") else "") for r in priced]
    text = f"{subject}: " + ", ".join(parts) + "."
    others = [r for r in avail if r is not best]
    if others:
        diff = min(r["value"] for r in others) - best["value"]
        cur = re.match(r"[^\d\s.,-]*", str(best.get("display") or "")).group(0)
        text += f" {best['name']} is cheaper by {cur}{diff:,.2f}." if diff > 0 else " They cost the same."
    missing = [r["name"] for r in rows if r.get("value") is None]
    if missing:
        text += " Not found on " + ", ".join(missing) + "."
    return {"rows": rows, "text": text, "best": best}
