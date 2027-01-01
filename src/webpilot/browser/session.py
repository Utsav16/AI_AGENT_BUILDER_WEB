"""A Playwright browser session that the agent drives by element number.

Design choices:
- Chromium-based browsers only (bundled Chromium, Edge or Chrome), because the agent reads the
  page through CDP's accessibility tree.
- Playwright talks to the browser over a pipe, so no remote-debugging port is opened.
- Clicks go to the element's on-screen centre after a hit test, so an overlay (cookie banner,
  modal) is reported instead of being clicked through.
"""

from __future__ import annotations

import base64
import fnmatch
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlparse

from .snapshot import Snapshot, render_ax_tree


class ActionError(Exception):
    """An action could not be performed; the message is shown to the model."""


@dataclass
class PageInfo:
    url: str
    title: str
    scroll_y: int
    scroll_height: int
    viewport_height: int
    tab_index: int
    tab_count: int

    @property
    def scroll_position(self) -> str:
        if self.scroll_height <= self.viewport_height + 4:
            return "whole page visible"
        if self.scroll_y <= 2:
            return "top"
        if self.scroll_y + self.viewport_height >= self.scroll_height - 4:
            return "bottom"
        pct = int(100 * self.scroll_y / max(1, self.scroll_height - self.viewport_height))
        return f"{pct}% down"


def host_matches(host: str, patterns: list[str]) -> bool:
    host = (host or "").lower()
    for p in patterns:
        p = p.lower().strip()
        if not p:
            continue
        if p.startswith("*."):
            if host == p[2:] or host.endswith(p[1:]):
                return True
        elif fnmatch.fnmatch(host, p) or host == p:
            return True
    return False


@dataclass
class NetworkPolicy:
    """Which navigations are allowed. A guard against wandering, not a sandbox."""

    allowed: list[str] = field(default_factory=list)  # empty = all hosts allowed
    blocked: list[str] = field(default_factory=list)
    offline: bool = False  # abort every request the router does not serve

    def allows(self, host: str) -> bool:
        if self.blocked and host_matches(host, self.blocked):
            return False
        return not self.allowed or host_matches(host, self.allowed)


Router = Callable[[Any], bool]  # receives a Playwright Route; returns True if it handled it


def launch_chromium(pw: Any, choice: str = "auto", headless: bool = True, args: list[str] | None = None):
    """Launch a Chromium-based browser: the bundled Chromium, else Edge, else Chrome (or the one asked for)."""
    order = {"auto": [None, "msedge", "chrome"], "chromium": [None], "msedge": ["msedge"], "edge": ["msedge"],
             "chrome": ["chrome"]}.get(choice, [choice])
    errors = []
    for channel in order:
        try:
            kwargs: dict[str, Any] = {"headless": headless}
            if args:
                kwargs["args"] = args
            if channel:
                kwargs["channel"] = channel
            return pw.chromium.launch(**kwargs)
        except Exception as e:  # missing executable -> try the next channel
            errors.append(f"{channel or 'bundled chromium'}: {str(e).splitlines()[0][:160]}")
    raise RuntimeError("could not start a Chromium-based browser. Run `playwright install chromium`, "
                       "or install Edge/Chrome.\n" + "\n".join(errors))


class BrowserSession:
    def __init__(self, browser: str = "auto", headless: bool = True, viewport: tuple[int, int] = (1280, 900),
                 policy: NetworkPolicy | None = None, router: Router | None = None,
                 dialog_handler: Callable[[str, str], bool] | None = None, max_snapshot_chars: int = 12000,
                 playwright: Any = None):
        self.browser_choice = browser
        self._shared_pw = playwright  # reuse a running Playwright (the Deck runs its window and the agent on one)
        self.headless = headless
        self.viewport = viewport
        self.policy = policy or NetworkPolicy()
        self.router = router
        self.dialog_handler = dialog_handler  # (type, message) -> accept?
        self.max_snapshot_chars = max_snapshot_chars
        self.request_log: list[tuple[str, str, bool]] = []  # (method, url, is_navigation)
        self.blocked_navigations: list[str] = []
        self.notices: list[str] = []
        self._pw = None
        self._browser = None
        self.context = None
        self.page = None
        self._cdp = None
        self._snapshot: Snapshot | None = None
        self._new_pages: list[Any] = []

    @property
    def browser(self):
        """The Playwright browser (Mission Control opens its own context in it)."""
        return self._browser

    # -- lifecycle -------------------------------------------------------------------------
    def start(self) -> "BrowserSession":
        from playwright.sync_api import sync_playwright

        self._pw = self._shared_pw or sync_playwright().start()
        self._browser = self._launch()
        self.context = self._browser.new_context(viewport={"width": self.viewport[0], "height": self.viewport[1]},
                                                 locale="en-US")
        if self.router or self.policy.allowed or self.policy.blocked or self.policy.offline:
            self.context.route("**/*", self._route)
        self.context.on("page", self._new_pages.append)
        self._attach(self.context.new_page())
        self._new_pages.clear()
        return self

    def _launch(self):
        return launch_chromium(self._pw, self.browser_choice, self.headless)

    def close(self) -> None:
        for closer in (lambda: self.context and self.context.close(), lambda: self._browser and self._browser.close(),
                       lambda: self._pw and not self._shared_pw and self._pw.stop()):
            try:
                closer()
            except Exception:
                pass

    def __enter__(self) -> "BrowserSession":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    def _attach(self, page) -> None:
        self.page = page
        self._cdp = self.context.new_cdp_session(page)
        self._cdp.send("DOM.enable")
        self._cdp.send("Accessibility.enable")
        page.on("dialog", self._on_dialog)
        self._snapshot = None

    # -- network ---------------------------------------------------------------------------
    def _route(self, route) -> None:
        req = route.request
        is_nav = req.is_navigation_request()
        self.request_log.append((req.method, req.url, is_nav))
        host = urlparse(req.url).hostname or ""
        if self.policy.blocked and host_matches(host, self.policy.blocked):  # blocked hosts: every request
            if is_nav:
                self.blocked_navigations.append(req.url)
            route.abort("blockedbyclient")
            return
        if self.router and self.router(route):
            return
        if self.policy.offline:
            if is_nav:
                self.blocked_navigations.append(req.url)
            route.abort("blockedbyclient")
            return
        if is_nav and not self.policy.allows(host):
            self.blocked_navigations.append(req.url)
            route.abort("blockedbyclient")
            return
        route.continue_()

    def _on_dialog(self, dialog) -> None:
        kind, msg = dialog.type, dialog.message
        accept = True
        if kind in ("confirm", "beforeunload") and self.dialog_handler:
            accept = self.dialog_handler(kind, msg)
        elif kind == "prompt":
            accept = False
        self.notices.append(f"The page showed a {kind} dialog: {msg!r} ({'accepted' if accept else 'dismissed'}).")
        try:
            dialog.accept() if accept else dialog.dismiss()
        except Exception:
            pass

    # -- observation -----------------------------------------------------------------------
    def _settle(self, ms: int = 300) -> None:
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        self.page.wait_for_timeout(ms)
        if self._new_pages:  # a click opened a new tab: follow it
            newest = self._new_pages[-1]
            self._new_pages.clear()
            try:
                newest.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:
                pass
            self._attach(newest)
            self.notices.append("A new tab opened; you are now on it.")

    def snapshot(self) -> Snapshot:
        nodes = self._cdp.send("Accessibility.getFullAXTree").get("nodes", [])
        self._snapshot = render_ax_tree(nodes, max_chars=self.max_snapshot_chars)
        return self._snapshot

    def page_info(self) -> PageInfo:
        try:
            d = self.page.evaluate("() => ({y: Math.round(scrollY), h: Math.round(document.documentElement.scrollHeight), "
                                   "v: innerHeight})")
        except Exception:
            d = {"y": 0, "h": 0, "v": self.viewport[1]}
        pages = self.context.pages
        return PageInfo(url=self.page.url, title=self._safe_title(), scroll_y=d["y"], scroll_height=d["h"],
                        viewport_height=d["v"], tab_index=pages.index(self.page) + 1 if self.page in pages else 1,
                        tab_count=len(pages))

    def _safe_title(self) -> str:
        try:
            return self.page.title()
        except Exception:
            return ""

    def screenshot_b64(self) -> str:
        return base64.b64encode(self.page.screenshot(type="jpeg", quality=60)).decode("ascii")

    def take_notices(self) -> list[str]:
        out, self.notices = self.notices, []
        return out

    def frame_urls(self) -> list[str]:
        return [f.url for f in self.page.frames]

    # -- element helpers -------------------------------------------------------------------
    def _backend(self, eid: int) -> int:
        if self._snapshot is None or eid not in self._snapshot.id_map:
            raise ActionError(f"There is no element [{eid}] in the current page snapshot. Element numbers change "
                              "every step: use one from the latest snapshot.")
        return self._snapshot.id_map[eid]

    def element_name(self, eid: int) -> str:
        return (self._snapshot.names.get(eid, "") if self._snapshot else "")

    def element_role(self, eid: int) -> str:
        return (self._snapshot.roles.get(eid, "") if self._snapshot else "")

    def _object_id(self, backend: int) -> str:
        try:
            return self._cdp.send("DOM.resolveNode", {"backendNodeId": backend})["object"]["objectId"]
        except Exception:
            raise ActionError("That element no longer exists on the page (it changed). Look at the new snapshot.") from None

    def _call(self, object_id: str, fn: str, *args: Any) -> Any:
        res = self._cdp.send("Runtime.callFunctionOn", {
            "objectId": object_id, "functionDeclaration": fn,
            "arguments": [{"value": a} for a in args], "returnByValue": True})
        if res.get("exceptionDetails"):
            raise ActionError("The page raised an error while handling that element.")
        return (res.get("result") or {}).get("value")

    def _center(self, backend: int) -> tuple[float, float]:
        try:
            self._cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend})
        except Exception:
            pass
        quads = []
        try:
            quads = self._cdp.send("DOM.getContentQuads", {"backendNodeId": backend}).get("quads") or []
        except Exception:
            pass
        if not quads:
            raise ActionError("That element is not visible on screen (it may be hidden, collapsed or inside a closed menu).")
        q = quads[0]
        xs, ys = q[0::2], q[1::2]
        x, y = sum(xs) / 4, sum(ys) / 4
        if max(xs) - min(xs) < 1 or max(ys) - min(ys) < 1:
            raise ActionError("That element has no size on screen, so it cannot be clicked.")
        return x, y

    _HIT_TEST = """function(x, y) {
        const e = document.elementFromPoint(x, y);
        if (!e) return 'ok';
        if (e === this || this.contains(e) || e.contains(this)) return 'ok';
        const lbl = (this.labels && this.labels[0]) || null;
        if (lbl && (lbl === e || lbl.contains(e))) return 'ok';
        const t = (e.getAttribute('aria-label') || e.innerText || e.tagName || '').trim().replace(/\\s+/g, ' ');
        return 'covered:' + t.slice(0, 80);
    }"""

    # -- actions ---------------------------------------------------------------------------
    def click(self, eid: int) -> str:
        backend = self._backend(eid)
        x, y = self._center(backend)
        hit = self._call(self._object_id(backend), self._HIT_TEST, x, y)
        if isinstance(hit, str) and hit.startswith("covered:"):
            raise ActionError(f"Another element is covering [{eid}]: {hit[8:]!r}. Close or dismiss it first "
                              "(for example a cookie banner or dialog).")
        role = self.element_role(eid)
        self.page.mouse.click(x, y)
        self._settle()
        msg = f"Clicked [{eid}] {role} {self.element_name(eid)!r}"
        if role in self._TOGGLES:  # say what the click did, so a model never toggles a box twice by mistake
            try:
                state = self._call(self._object_id(backend), self._CHECKED)
            except Exception:
                state = ""
            if state:
                return msg + f"; it is now {state}."
        return msg + "."

    _TOGGLES = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"}
    _CHECKED = """function() {
        if (typeof this.checked === 'boolean') return this.checked ? 'checked' : 'unchecked';
        const a = this.getAttribute('aria-checked');
        return a === 'true' ? 'checked' : (a === 'false' ? 'unchecked' : (a || ''));
    }"""

    def type_text(self, eid: int, text: str, press_enter: bool = False, display_text: str | None = None) -> str:
        backend = self._backend(eid)
        role = self.element_role(eid)
        if role not in ("textbox", "searchbox", "combobox", "spinbutton"):
            raise ActionError(f"[{eid}] is a {role}, not a text field.")
        self._center(backend)
        try:
            self._cdp.send("DOM.focus", {"backendNodeId": backend})
        except Exception:
            raise ActionError(f"[{eid}] cannot take keyboard focus (it may be disabled).") from None
        self._call(self._object_id(backend), "function(){ if (this.select) this.select(); }")
        if text:
            self.page.keyboard.type(text)
        else:
            self.page.keyboard.press("Backspace")
        if press_enter:
            self.page.keyboard.press("Enter")
        self._settle()
        shown = display_text if display_text is not None else repr(text)
        return f"Typed {shown} into [{eid}] {self.element_name(eid)!r}" + (" and pressed Enter." if press_enter else ".")

    _SELECT = """function(wanted) {
        if (!(this instanceof HTMLSelectElement)) return {err: 'not-select'};
        const norm = s => (s || '').trim().toLowerCase();
        const w = norm(wanted);
        const opts = Array.from(this.options);
        const o = opts.find(o => norm(o.label) === w || norm(o.text) === w || norm(o.value) === w)
               || opts.find(o => norm(o.text).includes(w));
        if (!o) return {err: 'no-option', options: opts.map(o => o.text.trim())};
        this.value = o.value;
        this.dispatchEvent(new Event('input', {bubbles: true}));
        this.dispatchEvent(new Event('change', {bubbles: true}));
        return {ok: o.text.trim()};
    }"""

    def select_option(self, eid: int, option: str) -> str:
        backend = self._backend(eid)
        res = self._call(self._object_id(backend), self._SELECT, option) or {}
        if res.get("err") == "not-select":
            raise ActionError(f"[{eid}] is not a dropdown (<select>). Click it, then click the option you want.")
        if res.get("err") == "no-option":
            raise ActionError(f"No option {option!r} in [{eid}]. Options are: {', '.join(res.get('options', [])[:20])}.")
        self._settle(200)
        return f"Selected {res.get('ok')!r} in [{eid}] {self.element_name(eid)!r}."

    def scroll(self, direction: str) -> str:
        info = self.page_info()
        delta = int(info.viewport_height * 0.8) * (-1 if direction == "up" else 1)
        self.page.mouse.move(self.viewport[0] / 2, self.viewport[1] / 2)
        self.page.mouse.wheel(0, delta)
        self.page.wait_for_timeout(250)
        return f"Scrolled {direction}. Now: {self.page_info().scroll_position}."

    def goto(self, url: str) -> str:
        if not urlparse(url).scheme:
            url = "https://" + url
        host = urlparse(url).hostname or ""
        if not self.policy.allows(host):
            self.blocked_navigations.append(url)
            raise ActionError(f"Navigation to {host} is not allowed by the run's domain policy.")
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=20000)
        except Exception as e:
            msg = str(e).splitlines()[0]
            if "ERR_BLOCKED_BY_CLIENT" in msg:
                raise ActionError(f"Navigation to {host} was blocked by the run's network policy.") from None
            raise ActionError(f"Could not open {url}: {msg[:160]}") from None
        self._settle(200)
        return f"Opened {self.page.url}."

    def back(self) -> str:
        self.page.go_back(wait_until="domcontentloaded", timeout=10000)
        self._settle(200)
        return f"Went back to {self.page.url}."

    def press_key(self, key: str) -> str:
        if not key or len(key) > 30:
            raise ActionError("Give a key name such as Enter, Escape, Tab or ArrowDown.")
        try:
            self.page.keyboard.press(key)
        except Exception:
            raise ActionError(f"Unknown key {key!r}. Use names like Enter, Escape, Tab, ArrowDown, PageDown.") from None
        self._settle(200)
        return f"Pressed {key}."

    _SUBMIT_LABEL = """function() {
        const el = this && this.nodeType === 1 ? this : document.activeElement;
        const form = el && (el.form || (el.closest && el.closest('form')));
        if (!form) return null;
        const b = form.querySelector('button[type=submit], input[type=submit], button:not([type])');
        if (!b) return 'submit';
        return (b.innerText || b.value || b.getAttribute('aria-label') || 'submit').trim();
    }"""

    def form_submit_label(self, eid: int | None) -> str | None:
        """Label of the submit button of the form that contains element `eid` (or the focused element)."""
        if eid is not None:
            return self._call(self._object_id(self._backend(eid)), self._SUBMIT_LABEL)
        res = self.page.evaluate(f"() => ({self._SUBMIT_LABEL}).call(document.activeElement)")
        return res

    def read_text(self, max_chars: int = 6000) -> str:
        try:
            text = self.page.evaluate("() => document.body ? document.body.innerText : ''") or ""
        except Exception:
            text = ""
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n… ({len(text) - max_chars} more characters)"
        return text

    def wait(self, seconds: float) -> str:
        s = max(0.5, min(float(seconds), 10.0))
        time.sleep(s)
        self._settle(100)
        return f"Waited {s:g} s."
