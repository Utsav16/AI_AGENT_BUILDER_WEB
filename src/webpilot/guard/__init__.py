"""The data-flow firewall: personal data from memory may not leave for a site you haven't approved.

An agent with memory knows your email, phone and card numbers. A prompt injection no longer needs
to steal them from you; it only has to persuade the agent to type them somewhere. So every value that
looks like personal data in your documents and saved facts is registered (only a hash of it is kept
for remembered approvals), and whenever the agent is about to type one into a page or put one in a
URL, the destination site is checked:

- On a task that asks to fill something in ("sign me up", "order…"), the site you started on may
  receive your details; any other site needs your approval.
- On a read-only task ("how many days…?"), no site may receive them without your approval.
- An approval is remembered per value and site, like a password manager remembers where a password
  belongs. A denial blocks the action and tells the model not to try another way.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from typing import Any, Iterable

from ..memory.store import site_of

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w+])\+?\d[\d\s().-]{8,}\d(?!\w)")
CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
FILL_INTENT = re.compile(
    r"\b(?:(?:create|open|make|set ?up|start)(?:\s+[\w'-]+){0,3}?\s+(?:account|profile|order|booking|reservation|"
    r"application|subscription)|sign (?:me )?up|register|log ?in|sign in|order|buy|purchase|book|reserve|apply|subscribe|"
    r"join|enrol+|fill(?: in| out)?|submit|check ?out|deliver|ship|pay|contact|send|message)\b", re.I)
QUESTION = re.compile(r"^\s*(what|which|how|when|where|who|whom|whose|why|is|are|was|were|does|do|did|can|could|"
                      r"should|will|would|has|have)\b", re.I)


def is_fill_task(task: str) -> bool:
    """Does the task ask me to fill something in (so the start site may receive your details)?
    Questions never do: "Which order shipped…?" is about orders, not an order."""
    for sentence in re.split(r"(?<=[.!?])\s+", (task or "").strip()):
        if QUESTION.match(sentence) or sentence.rstrip().endswith("?"):
            continue
        if FILL_INTENT.search(sentence):
            return True
    return False


SCHEMA = """
CREATE TABLE IF NOT EXISTS dataflow_grants(value_hash TEXT NOT NULL, site TEXT NOT NULL, created REAL NOT NULL,
  PRIMARY KEY(value_hash, site));
"""


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for d in reversed(digits):
        n = int(d)
        if alt:
            n = n * 2 - 9 if n * 2 > 9 else n * 2
        total += n
        alt = not alt
    return total % 10 == 0


def _hash(norm: str) -> str:
    return hashlib.sha256(("webpilot-dataflow:" + norm).encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Sensitive:
    kind: str  # email | phone | card
    norm: str  # normalised form used for matching
    masked: str  # what approvals and logs show
    source: str  # the document or fact it came from


def find_values(text: str, source: str = "") -> list[Sensitive]:
    out: list[Sensitive] = []
    for m in EMAIL.finditer(text or ""):
        v = m.group(0).strip(".").lower()
        user, _, domain = v.partition("@")
        out.append(Sensitive("email", v, f"{user[:2]}***@{domain}", source))
    for m in CARD.finditer(text or ""):
        d = re.sub(r"\D", "", m.group(0))
        if 13 <= len(d) <= 19 and _luhn(d):
            out.append(Sensitive("card", d, f"card ending {d[-4:]}", source))
    for m in PHONE.finditer(text or ""):
        d = re.sub(r"\D", "", m.group(0))
        if 10 <= len(d) <= 13 and not any(s.kind == "card" and d in s.norm for s in out):
            out.append(Sensitive("phone", d[-10:], f"phone ending {d[-4:]}", source))
    return out


class DataFlowGuard:
    def __init__(self, memory: Any, task: str, start_url: str | None = None):
        self.db = memory.db
        self.db.executescript(SCHEMA)
        self.values = self._collect(memory)
        self.start_site = site_of(start_url or "")
        self.fill_task = is_fill_task(task)
        self._run_grants: set[tuple[str, str]] = set()
        if self.fill_task and self.start_site:  # the site you asked me to fill things in on
            self._run_grants |= {(v.norm, self.start_site) for v in self.values}

    @staticmethod
    def _collect(memory: Any) -> list[Sensitive]:
        seen: dict[str, Sensitive] = {}
        for r in memory.db.execute("SELECT text, source FROM chunks WHERE kind IN ('doc','fact') AND quarantined=0"):
            for v in find_values(r["text"], r["source"]):
                seen.setdefault(v.norm, v)
        return list(seen.values())

    def _granted(self, v: Sensitive, site: str) -> bool:
        if (v.norm, site) in self._run_grants:
            return True
        return self.db.execute("SELECT 1 FROM dataflow_grants WHERE value_hash=? AND site=?",
                               (_hash(v.norm), site)).fetchone() is not None

    def check(self, text: str, site: str) -> list[Sensitive]:
        """Values in `text` that `site` has not been approved to receive."""
        if not self.values or not text:
            return []
        low, digits = text.lower(), re.sub(r"\D", "", text)
        hits = []
        for v in self.values:
            present = (v.norm in low) if v.kind == "email" else (len(v.norm) >= 10 and v.norm in digits)
            if present and not self._granted(v, site):
                hits.append(v)
        return hits

    def grant(self, values: Iterable[Sensitive], site: str) -> None:
        for v in values:
            self._run_grants.add((v.norm, site))
            self.db.execute("INSERT OR IGNORE INTO dataflow_grants(value_hash, site, created) VALUES (?,?,?)",
                            (_hash(v.norm), site, time.time()))
        self.db.commit()

    @staticmethod
    def describe(values: list[Sensitive], site: str) -> str:
        what = ", ".join(f"your {v.kind} ({v.masked}, from {v.source or 'memory'})" for v in values)
        return f"share {what} with {site or 'this page'}"


def revoke_all(memory: Any) -> int:
    memory.db.executescript(SCHEMA)
    n = memory.db.execute("DELETE FROM dataflow_grants").rowcount
    memory.db.commit()
    return n
