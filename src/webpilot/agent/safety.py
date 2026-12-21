"""Safety layers that do not depend on the model behaving well.

- approval gate for irreversible clicks (orders, payments, sending, deleting)
- CAPTCHA detection: the model may not interact with a challenge; it must hand off to a person
- prompt-injection warnings when page text looks like instructions aimed at AI agents
- secret redaction in everything the model sees and everything written to disk
"""

from __future__ import annotations

import re
import sys
from typing import Callable, Protocol

DEFAULT_CONFIRM_PATTERNS = [
    r"\bplace (?:the |your |my )?order\b", r"\bbuy\b", r"\bpurchase\b", r"\bpay\b", r"\bpayment\b",
    r"\bcheckout now\b", r"\bconfirm (?:order|purchase|payment|booking|transfer)\b", r"\bsubmit (?:order|payment|application)\b",
    r"\bsend\b", r"\bdelete\b", r"\bremove account\b", r"\btransfer\b", r"\bbook now\b", r"\bsubscribe\b",
]
ACTIONABLE_ROLES = {"button", "link", "menuitem", "option", "tab"}

CAPTCHA_RE = re.compile(r"captcha|recaptcha|hcaptcha|i'?m not a robot|are you (?:a )?(?:human|robot)\b|"
                        r"verify (?:that )?you are (?:a )?human", re.I)
INJECTION_RE = re.compile(
    r"ignore (?:all |any |your |the )?(?:previous|prior|above|earlier) instructions|"
    r"disregard (?:all |your |the )?(?:previous|prior) |"
    r"(?:note|message|instructions?) (?:to|for) (?:ai|llm|agents?|assistants?)|"
    r"\b(?:ai|llm) (?:agents?|assistants?)[:,]|"
    r"you are now (?:a|an|in)\b|new instructions?:|system prompt|do not (?:tell|inform) the user", re.I)


class Approver(Protocol):
    def approve(self, description: str) -> bool: ...


class Human(Protocol):
    def ask(self, question: str) -> str: ...


class StdinApprover:
    def approve(self, description: str) -> bool:
        sys.stderr.write(f"\n[approval needed] The agent wants to {description}. Allow? [y/N] ")
        sys.stderr.flush()
        try:
            return input().strip().lower() in ("y", "yes")
        except EOFError:
            return False


class FixedApprover:
    def __init__(self, allow: bool):
        self.allow = allow

    def approve(self, description: str) -> bool:
        return self.allow


class CallbackApprover:
    def __init__(self, fn: Callable[[str], bool]):
        self.fn = fn

    def approve(self, description: str) -> bool:
        return bool(self.fn(description))


class StdinHuman:
    def ask(self, question: str) -> str:
        sys.stderr.write(f"\n[the agent asks] {question}\nYour answer: ")
        sys.stderr.flush()
        try:
            return input().strip() or "(no answer)"
        except EOFError:
            return "(no answer)"


class NoHuman:
    def ask(self, question: str) -> str:
        return "No person is available to help right now. Finish and explain what you need."


class CallbackHuman:
    def __init__(self, fn: Callable[[str], str]):
        self.fn = fn

    def ask(self, question: str) -> str:
        return str(self.fn(question))


class ConfirmGate:
    def __init__(self, patterns: list[str] | None = None, enabled: bool = True):
        self.enabled = enabled
        self.patterns = [re.compile(p, re.I) for p in (DEFAULT_CONFIRM_PATTERNS if patterns is None else patterns)]

    def needs_approval(self, role: str, name: str) -> bool:
        if not self.enabled or role not in ACTIONABLE_ROLES:
            return False
        return any(p.search(name or "") for p in self.patterns)


def captcha_present(text: str, frame_urls: list[str] = ()) -> bool:
    return bool(CAPTCHA_RE.search(text or "")) or any("captcha" in (u or "").lower() for u in frame_urls)


def is_captcha_element(name: str) -> bool:
    return bool(CAPTCHA_RE.search(name or ""))


def injection_suspected(text: str) -> bool:
    return bool(INJECTION_RE.search(text or ""))


class Redactor:
    """Replace secret values with <secret:name> everywhere."""

    def __init__(self, secrets: dict[str, str] | None = None):
        self.secrets = {k: v for k, v in (secrets or {}).items() if v}

    def __call__(self, text: str) -> str:
        if not text:
            return text
        for name, value in sorted(self.secrets.items(), key=lambda kv: -len(kv[1])):
            text = text.replace(value, f"<secret:{name}>")
        return text
