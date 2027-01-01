"""Check the citations in an answer: does each ref exist, and does the cited text support the answer?

A cheap, explainable check rather than a second model call: the answer's numbers must appear in the
cited passage, and enough of its content words must too. It catches the common failure of small
models, which is citing a real passage that says something else.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .embed import STOP as _STOP
from .embed import tokens
from .store import Memory, parse_ref

STOP = _STOP | {"answer", "cite", "cited", "citation", "memory", "page"}
NUM = re.compile(r"\d+(?:[.,]\d+)*")


def content_terms(text: str) -> set[str]:
    return {t for t in tokens(text) if len(t) > 2 and t not in STOP and not t.isdigit()}


def numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in NUM.findall(text or "")}


REF = re.compile(r"\[?\bm\d+\b\]?", re.I)


def support(answer: str, passage: str) -> float:
    """0..1: how well the passage supports the answer. Refs such as [m4] in the answer are not evidence."""
    answer = REF.sub(" ", answer or "")
    nums, pnums = numbers(answer), numbers(passage)
    terms, pterms = content_terms(answer), content_terms(passage)
    term_score = len(terms & pterms) / len(terms) if terms else 0.0
    if nums:
        num_score = len(nums & pnums) / len(nums)
        return round(0.6 * num_score + 0.4 * term_score, 3)
    return round(term_score, 3)


def check_citations(answer: str, citations: Iterable[Any], memory: Memory | None = None,
                    visited_urls: Iterable[str] = (), threshold: float = 0.3) -> list[dict[str, Any]]:
    visited = {u.rstrip("/") for u in visited_urls if u}
    out: list[dict[str, Any]] = []
    for c in citations or []:
        c = str(c).strip()
        if not c:
            continue
        item: dict[str, Any] = {"ref": c, "found": False, "supported": False, "score": 0.0, "source": "", "kind": ""}
        rid = parse_ref(c)
        if rid is not None and memory is not None:
            hit = memory.get(rid)
            if hit and not hit.quarantined:
                s = support(answer, hit.text)
                item.update(found=True, kind=hit.kind, source=hit.source, score=s, supported=s >= threshold,
                            quote=" ".join(hit.text.split())[:220])
            elif hit:
                item.update(kind=hit.kind, source=hit.source, note="cites a quarantined passage")
        elif re.match(r"^https?://", c):
            item.update(kind="url", source=c, found=c.rstrip("/") in visited)
            if memory is not None and item["found"]:
                best = max((support(answer, h.text) for h in memory.search(answer or c, k=8, kinds=["page"])
                            if h.source.rstrip("/") == c.rstrip("/")), default=0.0)
                item.update(score=best, supported=best >= threshold)
        out.append(item)
    return out


def citation_summary(checked: list[dict[str, Any]]) -> str:
    if not checked:
        return "no citations"
    ok = sum(1 for c in checked if c["supported"])
    return f"{ok}/{len(checked)} citations verified"
