"""Understand a request typed (or said) to the Deck: answer from memory, browse, watch, brief or remember.

Rules first (instant, no model): they cover the common phrasings. A model is asked only when the rules
cannot tell, so a laptop CPU never waits 30 seconds just to decide what you meant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..guard import QUESTION

DEMO_SITES = {
    "demoshop": "https://shop.webpilot.test/index.html",
    "demo shop": "https://shop.webpilot.test/index.html",  # how speech-to-text writes it
    "market place": "https://market.webpilot.test/index.html",
    "cloud note": "https://forms.webpilot.test/index.html",
    "the shop": "https://shop.webpilot.test/index.html",
    "shop": "https://shop.webpilot.test/index.html",
    "marketplace": "https://market.webpilot.test/index.html",
    "cloudnote": "https://forms.webpilot.test/index.html",
    "help center": "https://help.webpilot.test/index.html",
    "help centre": "https://help.webpilot.test/index.html",
    "orders": "https://orders.webpilot.test/index.html",
    "myaccount": "https://account.webpilot.test/login.html",
    "my account": "https://account.webpilot.test/login.html",
    "daily ledger": "https://news.webpilot.test/index.html",
}
SITE_NAMES = {
    "https://shop.webpilot.test/index.html": "DemoShop",
    "https://market.webpilot.test/index.html": "MarketPlace",
    "https://forms.webpilot.test/index.html": "CloudNote sign-up",
    "https://help.webpilot.test/index.html": "DemoShop Help Center",
    "https://orders.webpilot.test/index.html": "Order history",
    "https://account.webpilot.test/login.html": "MyAccount",
    "https://news.webpilot.test/index.html": "The Daily Ledger",
}
URL = re.compile(r"https?://[^\s<>\"')]+", re.I)
ACTION = re.compile(r"\b(add|buy|order|sign ?up|sign me up|create|register|log ?in|sign in|book|open|go to|visit|find|"
                    r"search|look up|check|compare|fill|submit|change|set|turn on|turn off|save|download|subscribe|"
                    r"cancel|send|place)\b", re.I)


@dataclass
class Intent:
    kind: str  # run | ask | watch | compare | plan | explain | brief | remember
    text: str
    start_url: str | None = None
    watch: dict[str, Any] = field(default_factory=dict)
    fact: str = ""
    why: str = ""


def known_site(text: str, sites: dict[str, str]) -> str | None:
    """The first site named in the text (a comparison starts where the sentence starts)."""
    low = text.lower()
    found = []
    for name, url in sites.items():
        m = re.search(r"\b" + re.escape(name) + r"\b", low)
        if m:
            found.append((m.start(), -len(name), url))
    return min(found)[2] if found else None


WATCH_LEAD = re.compile(r"^.*?\b(?:(?:tell|let|notify|alert|ping|warn) me(?: know)? (?:when|if)|"
                        r"watch|monitor|keep an eye on)\s+", re.I)
WATCH_COND = re.compile(r"\b((?:drops?|falls?|goes|gets|is|comes|becomes)\s+(?:back\s+)?(?:below|under|above|over|"
                        r"less than|more than|to)\s*[$€£₹]?\s*[\d.,]+|(?:drops?|falls?|changes?|goes down|goes up|rises?|"
                        r"gets cheaper|is cheaper|gets more expensive)|(?:is |comes |gets )?back in stock|in stock)\s*[.?!]*$", re.I)


SITE_MENTION = re.compile(r"\s*\b(?:on|at|in|from)\s+(?:the\s+)?(?:" + "|".join(map(re.escape, DEMO_SITES)) + r")\b",
                          re.I)


def _watch_spec(text: str, start_url: str | None) -> dict[str, Any]:
    core = " ".join(SITE_MENTION.sub(" ", text).split())
    cond = WATCH_COND.search(core)
    condition = cond.group(1).strip() if cond else "changes"
    subject = WATCH_LEAD.sub("", core)
    inner = WATCH_COND.search(subject)
    if inner:
        subject = subject[: inner.start()]
    subject = re.sub(r"\b(?:the price of|price of|the cost of)\b", " ", subject, flags=re.I)
    subject = re.sub(r"^\s*the\s+", "", " ".join(subject.split()), flags=re.I)
    subject = re.sub(r"(?:'s)?\s+(?:price|cost)\s*$", "", subject, flags=re.I).strip(" ,.") or "value"
    price = bool(re.search(r"[$€£₹]|\bprice\b|\bcost\b|cheaper|expensive|drops?|falls?|below|under|above|over",
                           text, re.I))
    question = f"What is the price of the {subject}?" if price else f"What does the page say about the {subject}?"
    return {"subject": subject, "condition": condition, "question": question, "url": start_url}


def route(text: str, sites: dict[str, str] | None = None) -> Intent:
    sites = DEMO_SITES if sites is None else sites
    t = " ".join((text or "").split())
    low = t.lower()
    url = URL.search(t)
    start = url.group(0) if url else known_site(t, sites)
    if re.match(r"^(brief me|briefing|give me (?:a|the) brief|what'?s new|what did i miss|status(?: report)?|"
                r"morning report|daily brief)\b", low):
        return Intent("brief", t, why="briefing words")
    if re.search(r"\b(?:tell|let|notify|alert|ping|warn) me(?: know)? (?:when|if)\b|^(?:watch|monitor|keep an eye on)\b",
                 low):
        return Intent("watch", t, start_url=start, watch=_watch_spec(t, start), why="watch words")
    if re.match(r"^(?:why|how come|explain)\b", low):
        return Intent("explain", t, why="asks about the last mission")
    buy = re.search(r"\bcheapest\s+(.+?)\s+(?:across|between|on|from)\s+(.+?)\s+and\s+(?:add|buy|put|order)\b", t, re.I)
    if buy:
        named = [u for n, u in sites.items() if re.search(r"\b" + re.escape(n) + r"\b", buy.group(2).lower())]
        urls = list(dict.fromkeys(named)) or ([sites["demoshop"], sites["marketplace"]] if "marketplace" in sites else [])
        subj = re.sub(r"(?i)^the\s+", "", buy.group(1).strip())
        if len(urls) >= 2:
            return Intent("plan", t, start_url=urls[0], watch={"subject": subj, "urls": urls},
                          why="compare, then buy where it is cheapest")
    cmp_ = re.search(r"\b(?:compare|which (?:shop|site|store) (?:sells|has)|where is|is (?:the )?.+? cheaper)\b", low)
    if cmp_ and (re.search(r"\bcompare\b", low) or "cheaper" in low):
        named = [u for n, u in sites.items() if re.search(r"\b" + re.escape(n) + r"\b", low)]
        urls = list(dict.fromkeys(named)) or ([sites["demoshop"], sites["marketplace"]] if "marketplace" in sites else [])
        subj = re.sub(r"(?i)^.*?\b(?:compare|is|where is|which (?:shop|site|store) (?:sells|has))\s+(?:the\s+)?"
                      r"(?:price of\s+(?:the\s+)?|prices? for\s+(?:the\s+)?)?", "", t)
        subj = SITE_MENTION.sub(" ", subj)
        subj = re.sub(r"(?i)\b(?:cheaper|price|prices|across|between|and|or|,)\b.*$", "", subj).strip(" ?.,")
        subj = re.sub(r"(?i)^the\s+", "", subj)
        if subj and len(urls) >= 2:
            return Intent("compare", t, start_url=urls[0], watch={"subject": subj, "urls": urls}, why="comparison")
    m = re.match(r"^(?:please\s+)?(?:remember|note|don'?t forget)(?: that)?[:,]?\s+(.+)$", t, re.I)
    if m:
        return Intent("remember", t, fact=m.group(1).strip(), why="remember words")
    question = bool(QUESTION.match(t) or t.endswith("?"))
    about_me = re.search(r"\b(?:my (?:notes?|documents?|files?|profile|details|preferences)|do i|did i|have i|am i|"
                         r"according to)\b", low)
    if question and (about_me or (not start and not ACTION.search(re.sub(r"^\W*\w+", "", low)))):
        return Intent("ask", t, why="a question: try memory first")
    return Intent("run", t, start_url=start, why="a task for the browser")


def known_sites_note(sites: dict[str, str] | None = None) -> str:
    names = SITE_NAMES if sites is None or sites is DEMO_SITES else {u: n for n, u in sites.items()}
    return "KNOWN SITES (use go_to_url): " + "; ".join(f"{n} {u}" for u, n in names.items())
