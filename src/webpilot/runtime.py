"""Shared plumbing for the CLI and the Deck: browser sessions, page fetchers and the agent-based learner."""

from __future__ import annotations

from typing import Any

from .browser.session import BrowserSession, NetworkPolicy


def open_session(demo_web: Any = None, browser: str = "auto", headless: bool = True, allowed: list[str] | None = None,
                 blocked: list[str] | None = None, playwright: Any = None) -> BrowserSession:
    """A session on the offline demo sites (pass an OfflineWeb) or on the real web (with an optional allow list)."""
    if demo_web is not None:
        policy = NetworkPolicy(allowed=["*.webpilot.test"], blocked=list(blocked or []), offline=True)
        return BrowserSession(browser=browser, headless=headless, router=demo_web, policy=policy, playwright=playwright)
    return BrowserSession(browser=browser, headless=headless, playwright=playwright,
                          policy=NetworkPolicy(allowed=list(allowed or []), blocked=list(blocked or [])))


def page_fetcher(session: BrowserSession):
    def fetch(url: str) -> tuple[str, str]:
        session.goto(url)
        return session.read_text(20000), session.page.url
    return fetch


def agent_learner(llm: Any, session: BrowserSession):
    """The first check of a watcher: the agent answers the question; the page it ends on is where the value lives."""
    from .agent.loop import Agent, AgentConfig

    def learn(w) -> tuple[str, str, str] | None:
        r = Agent(llm, session, AgentConfig(max_steps=8, reflect="off")).run(
            f"{w.question} Answer with the value only.", w.url)
        if r.status != "finished" or not r.answer:
            return None
        return r.answer, session.read_text(20000), session.page.url
    return learn
