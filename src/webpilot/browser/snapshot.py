"""Turn Chrome's accessibility tree into a compact text snapshot with numbered, clickable elements.

Example output:

    # Shop
    [1] textbox "Search products" value=""
    [2] button "Search"
    [3] combobox "Sort by" value="Price" options: Price | Name | Rating
    [4] checkbox "In stock only" (unchecked)
    | Wireless Mouse | $19.99 | In stock |
      [5] link "View Wireless Mouse"

Element numbers are valid only for the snapshot they appear in; the browser session keeps the
mapping from number to DOM node (`backendDOMNodeId`) for the current step.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

INTERACTIVE = {
    "button", "link", "textbox", "searchbox", "combobox", "listbox", "checkbox", "radio", "switch", "slider",
    "spinbutton", "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "treeitem", "option",
}
# Interactive roles whose children are themselves interactive and worth listing.
CONTAINERS = {"listbox", "tablist", "menu", "menubar", "tree", "radiogroup", "grid", "toolbar"}
SKIP_SUBTREE = {"InlineTextBox", "LineBreak", "LabelText", "MenuListPopup"}
SECTION_ROLES = {"dialog", "alertdialog"}
MAX_NAME = 120
MAX_TEXT = 300


@dataclass
class Snapshot:
    text: str
    id_map: dict[int, int]  # element number -> backendDOMNodeId
    roles: dict[int, str] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)
    truncated: bool = False
    all_text: str = ""  # every name and text seen, for safety scans

    @property
    def fingerprint(self) -> str:
        return hashlib.sha1(self.text.encode("utf-8")).hexdigest()[:12]


def _v(node: dict[str, Any], key: str) -> Any:
    val = node.get(key)
    return val.get("value") if isinstance(val, dict) else None


def _props(node: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for p in node.get("properties") or []:
        out[p.get("name")] = (p.get("value") or {}).get("value")
    return out


def _clip(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _quote(s: str) -> str:
    return '"' + _clip(s, MAX_NAME).replace("\\", "\\\\").replace('"', '\\"') + '"'


class _Renderer:
    def __init__(self, nodes: list[dict[str, Any]], max_chars: int):
        self.by_id = {n["nodeId"]: n for n in nodes}
        self.lines: list[str] = []
        self.id_map: dict[int, int] = {}
        self.roles: dict[int, str] = {}
        self.names: dict[int, str] = {}
        self.seen_text: list[str] = []
        self.max_chars = max_chars
        self.size = 0
        self.truncated = False

    def children(self, node: dict[str, Any]) -> list[dict[str, Any]]:
        return [self.by_id[c] for c in node.get("childIds") or [] if c in self.by_id]

    def emit(self, line: str) -> None:
        if self.truncated:
            return
        if self.size + len(line) + 1 > self.max_chars:
            self.truncated = True
            return
        self.lines.append(line)
        self.size += len(line) + 1

    def text_of(self, node: dict[str, Any]) -> str:
        """All visible text under a node (for table cells and list items)."""
        parts: list[str] = []

        def walk(n: dict[str, Any]) -> None:
            role = _v(n, "role")
            if role == "StaticText":
                parts.append(_v(n, "name") or "")
                return
            if role in SKIP_SUBTREE:
                return
            for c in self.children(n):
                walk(c)

        walk(node)
        return _clip(" ".join(p for p in parts if p.strip()), MAX_TEXT)

    def element_line(self, node: dict[str, Any], role: str, name: str, indent: str) -> None:
        backend = node.get("backendDOMNodeId")
        if backend is None:
            return
        eid = len(self.id_map) + 1
        self.id_map[eid] = backend
        self.roles[eid] = role
        self.names[eid] = name
        p = _props(node)
        bits = [f"[{eid}] {role} {_quote(name)}"]
        value = _v(node, "value")
        options: list[str] = []
        if role == "combobox":
            popup = [c for c in self.children(node) if _v(c, "role") == "MenuListPopup"]
            if popup:
                options = [_v(o, "name") or "" for o in self.children(popup[0]) if _v(o, "role") == "option"]
        if role in ("textbox", "searchbox", "combobox", "spinbutton", "slider") and value is not None:
            bits.append(f"value={_quote(str(value))}")
        desc = _v(node, "description")
        if desc and role in ("textbox", "searchbox", "combobox") and not value:
            bits.append(f"hint={_quote(desc)}")
        if options:
            shown = options[:15]
            bits.append("options: " + " | ".join(_clip(o, 40) for o in shown) + (" | …" if len(options) > 15 else ""))
        checked = p.get("checked")
        if checked is not None and role in ("checkbox", "switch", "menuitemcheckbox", "radio", "menuitemradio"):
            bits.append({"true": "(checked)", "false": "(unchecked)", "mixed": "(mixed)"}.get(str(checked).lower(), ""))
        if p.get("pressed") in (True, "true"):
            bits.append("(pressed)")
        if p.get("selected") is True and role in ("tab", "option", "treeitem"):
            bits.append("(selected)")
        if p.get("expanded") is not None and role not in ("combobox",):
            bits.append("(expanded)" if p.get("expanded") else "(collapsed)")
        for flag in ("disabled", "required", "readonly", "focused"):
            if p.get(flag) is True:
                bits.append(f"({flag})")
        if p.get("invalid") not in (None, "false", False):
            bits.append("(invalid)")
        self.seen_text.append(name)
        self.emit(indent + " ".join(b for b in bits if b))

    def visit(self, node: dict[str, Any], indent: str = "", in_select: bool = False) -> None:
        role = _v(node, "role") or ""
        name = _v(node, "name") or ""
        if node.get("ignored"):
            for c in self.children(node):
                self.visit(c, indent, in_select)
            return
        if role in SKIP_SUBTREE:
            return
        if role in INTERACTIVE and not (role == "option" and in_select):
            self.element_line(node, role, name, indent)
            if role in CONTAINERS:
                for c in self.children(node):
                    self.visit(c, indent + "  ", in_select)
            return
        if role == "heading":
            level = _props(node).get("level") or 2
            text = name or self.text_of(node)
            if text:
                self.seen_text.append(text)
                self.emit(indent + "#" * int(level) + " " + _clip(text, MAX_TEXT))
            return
        if role in ("image", "img") and name:
            self.seen_text.append(name)
            self.emit(indent + f"[image] {_clip(name, MAX_NAME)}")
            return
        if role == "Iframe":
            self.seen_text.append(name)
            self.emit(indent + f"[iframe] {_quote(name)}")
            return
        if role in SECTION_ROLES:
            self.emit(indent + f"--- {role} {_quote(name)} ---")
            for c in self.children(node):
                self.visit(c, indent, in_select)
            self.emit(indent + f"--- end {role} ---")
            return
        if role == "row":
            cells = [c for c in self.children(node) if _v(c, "role") in ("cell", "gridcell", "columnheader", "rowheader")]
            if cells:
                texts = [self.text_of(c) for c in cells]
                self.seen_text.extend(texts)
                self.emit(indent + "| " + " | ".join(texts) + " |")
                for c in cells:  # list controls inside the row
                    self._visit_interactive_only(c, indent + "  ")
                return
        if role == "StaticText":
            if name.strip():
                self.seen_text.append(name)
                self.emit(indent + _clip(name, MAX_TEXT))
            return
        if role == "listitem":
            kids = self.children(node)
            if kids and all(_v(k, "role") in ("StaticText", "InlineTextBox") for k in kids):
                text = self.text_of(node)
                if text:
                    self.seen_text.append(text)
                    self.emit(indent + "- " + text)
                return
        if role in ("alert", "status") and name:
            self.emit(indent + f"[{role}] {_clip(name, MAX_TEXT)}")
        # Merge runs of plain text children into one line; recurse into everything else.
        buf: list[str] = []
        for c in self.children(node):
            crole = _v(c, "role")
            if crole == "StaticText" and not c.get("ignored"):
                t = _v(c, "name") or ""
                if t.strip():
                    buf.append(t)
                continue
            if buf:
                joined = _clip(" ".join(buf), MAX_TEXT)
                self.seen_text.append(joined)
                self.emit(indent + joined)
                buf = []
            self.visit(c, indent, in_select=in_select or (role == "combobox"))
        if buf:
            joined = _clip(" ".join(buf), MAX_TEXT)
            self.seen_text.append(joined)
            self.emit(indent + joined)

    def _visit_interactive_only(self, node: dict[str, Any], indent: str) -> None:
        for c in self.children(node):
            role = _v(c, "role") or ""
            if c.get("ignored"):
                self._visit_interactive_only(c, indent)
            elif role in INTERACTIVE:
                self.element_line(c, role, _v(c, "name") or "", indent)
            else:
                self._visit_interactive_only(c, indent)


def render_ax_tree(nodes: list[dict[str, Any]], max_chars: int = 12000) -> Snapshot:
    """Render the flat node list returned by CDP `Accessibility.getFullAXTree`."""
    if not nodes:
        return Snapshot(text="(empty page)", id_map={})
    r = _Renderer(nodes, max_chars)
    roots = [n for n in nodes if not n.get("parentId")]
    for root in roots or nodes[:1]:
        r.visit(root)
    text = "\n".join(r.lines) or "(no readable content)"
    if r.truncated:
        text += "\n… (snapshot truncated: scroll down or use read_page to see more)"
    return Snapshot(text=text, id_map=r.id_map, roles=r.roles, names=r.names, truncated=r.truncated,
                    all_text="\n".join(r.seen_text))
