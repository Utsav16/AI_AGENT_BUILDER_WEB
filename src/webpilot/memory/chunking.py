"""Split documents and page snapshots into retrievable chunks."""

from __future__ import annotations

import html
import re

_ELEMENT = re.compile(r"^\s*\[\d+\]\s+")
_HIDDEN = re.compile(r"<(script|style|template|noscript)\b.*?</\1\s*>|<!--.*?-->", re.S | re.I)
_BLOCK_TAG = re.compile(r"</?(?:p|div|h[1-6]|li|ul|ol|tr|td|th|table|thead|tbody|section|article|header|footer|nav|"
                        r"main|aside|br|hr|form|label|button|option|select|title|blockquote|pre|dl|dt|dd|body|"
                        r"html|head|figure|figcaption|details|summary)\b[^>]*>", re.I)
_ANY_TAG = re.compile(r"<[^>]+>")


def snapshot_to_text(snapshot: str) -> str:
    """Accessibility snapshot -> readable text: drop the per-step element numbers, keep names and text."""
    lines = []
    for line in snapshot.splitlines():
        s = _ELEMENT.sub("", line).strip()
        if not s or s.startswith("---") or s.startswith("…"):
            continue
        lines.append(s)
    return "\n".join(lines)


def html_to_text(raw: str) -> str:
    """One line per block (paragraph, heading, list item...). Inline tags and source line breaks inside a
    block are joined, so a paragraph stays one line; that keeps injection quarantine paragraph-sized."""
    raw = _HIDDEN.sub(" ", raw)
    raw = re.sub(r"\s+", " ", raw)  # line breaks in HTML source mean nothing; blocks decide the lines
    raw = _BLOCK_TAG.sub("\n", raw)
    raw = _ANY_TAG.sub(" ", raw)
    lines = (" ".join(html.unescape(ln).split()) for ln in raw.split("\n"))
    return "\n".join(ln for ln in lines if ln)


def chunk_text(text: str, max_chars: int = 700, overlap: int = 120) -> list[str]:
    """Paragraph- and heading-aware chunks of at most ~max_chars, with a little overlap for context."""
    text = (text or "").strip()
    if not text:
        return []
    blocks, cur = [], []
    for line in text.splitlines():
        if line.lstrip().startswith("#") and cur:  # a heading starts a new block
            blocks.append("\n".join(cur))
            cur = []
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur))
    chunks: list[str] = []
    buf = ""
    for b in blocks:
        b = b.strip()
        if not b:
            continue
        if len(buf) + len(b) + 1 <= max_chars:
            buf = f"{buf}\n{b}" if buf else b
            continue
        if buf:
            chunks.append(buf)
        if len(b) <= max_chars:
            buf = b
            continue
        # a very long block: split on sentences, then hard-wrap
        sentences = re.split(r"(?<=[.!?])\s+", b)
        buf = ""
        for s in sentences:
            while len(s) > max_chars:
                if buf:
                    chunks.append(buf)
                    buf = ""
                chunks.append(s[:max_chars])
                s = s[max_chars - overlap:]
            if len(buf) + len(s) + 1 <= max_chars:
                buf = f"{buf} {s}" if buf else s
            else:
                chunks.append(buf)
                buf = (buf[-overlap:] + " " + s).strip() if overlap else s
    if buf:
        chunks.append(buf)
    return [c.strip() for c in chunks if c.strip()]
