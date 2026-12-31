"""Persistent hybrid memory: SQLite FTS5 (BM25) + dense vectors, fused with Reciprocal Rank Fusion.

Kinds of memory:
  page    - text the agent saw while browsing (web memory)
  doc     - your knowledge base (files you add)
  lesson  - what worked, or went wrong, on a site in earlier runs (experience memory)
  fact    - things the agent was asked to remember

Paragraphs of page and document text that look like prompt injections are stored apart and
*quarantined*: they are never retrieved for the model, so one malicious page cannot steer future
runs (memory poisoning). The clean paragraphs around them stay usable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..agent.safety import injection_suspected
from .chunking import chunk_text, html_to_text, snapshot_to_text
from .embed import STOP, Embedder, HashingEmbedder, dot, embed_queries, from_blob, normalise, to_blob, tokens

KINDS = ("page", "doc", "lesson", "fact")
SCOPES = {"all": KINDS, "documents": ("doc",), "web": ("page",), "lessons": ("lesson",), "facts": ("fact",)}
KIND_WEIGHT = {"lesson": 1.15, "fact": 1.1, "doc": 1.05, "page": 1.0}
RRF_K = 60
HALF_LIFE_DAYS = 30.0
BACKFILL_LIMIT = 2000

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
  site TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, hash TEXT NOT NULL, created REAL NOT NULL,
  run_id TEXT NOT NULL DEFAULT '', quarantined INTEGER NOT NULL DEFAULT 0, meta TEXT NOT NULL DEFAULT '{}',
  UNIQUE(kind, hash));
CREATE INDEX IF NOT EXISTS chunks_site ON chunks(site, kind);
CREATE TABLE IF NOT EXISTS vectors(chunk_id INTEGER NOT NULL, model TEXT NOT NULL, vec BLOB NOT NULL,
  PRIMARY KEY(chunk_id, model));
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, title, content='chunks', content_rowid='id',
  tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, text, title) VALUES (new.id, new.text, new.title); END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, text, title) VALUES ('delete', old.id, old.text, old.title);
  DELETE FROM vectors WHERE chunk_id = old.id; END;
"""


@dataclass
class Hit:
    id: int
    kind: str
    source: str
    title: str
    site: str
    text: str
    score: float = 0.0
    quarantined: bool = False
    created: float = 0.0
    why: dict[str, Any] = field(default_factory=dict)

    @property
    def ref(self) -> str:
        return f"m{self.id}"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["ref"] = self.ref
        return d


def site_of(url: str) -> str:
    m = re.match(r"^[a-z][a-z0-9+.-]*://([^/:?#]+)", url or "", re.I)
    return m.group(1).lower() if m else ""


def parse_ref(ref: Any) -> int | None:
    m = re.fullmatch(r"\s*\[?\s*m?(\d+)\s*\]?\s*", str(ref), re.I)
    return int(m.group(1)) if m else None


def _fts_query(q: str) -> str:
    seen, toks = set(), []
    for t in tokens(q):
        if len(t) > 1 and t not in seen and t not in STOP:
            seen.add(t)
            toks.append(t)
    return " OR ".join(f'"{t}"*' for t in toks[:32])


def split_quarantine(text: str) -> tuple[str, list[str]]:
    """Separate paragraphs that look like instructions aimed at AI agents from the clean text."""
    clean, flagged = [], []
    for para in (text or "").splitlines():
        (flagged if injection_suspected(para) else clean).append(para)
    return "\n".join(clean), [p.strip() for p in flagged if p.strip()]


class Memory:
    def __init__(self, path: str | os.PathLike | None = None, embedder: Embedder | None = None,
                 quarantine: bool = True):
        self.quarantine = quarantine  # False only for ablations: shows what poisoning does without it
        self.path = str(Path(path).expanduser()) if path else ":memory:"
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.embedder: Embedder = embedder or HashingEmbedder()
        self.fallback = HashingEmbedder()
        self._embedder_failed = False
        self._qcache: dict[tuple[str, str], list[float]] = {}

    @property
    def embedder_name(self) -> str:
        return self.fallback.name if self._embedder_failed else self.embedder.name

    # ------------------------------------------------------------------ writing
    def add(self, kind: str, text: str, *, source: str = "", title: str = "", site: str = "", run_id: str = "",
            meta: dict | None = None, chunk: bool = True, quarantine: bool = True) -> list[int]:
        """Store text (chunked) and return the ids of the new chunks. Exact duplicates are skipped."""
        if kind not in KINDS:
            raise ValueError(f"unknown memory kind {kind!r}")
        flagged: list[str] = []
        if kind in ("page", "doc") and quarantine and self.quarantine:
            text, flagged = split_quarantine(text)
        pieces = [(p, 0) for p in (chunk_text(text) if chunk else [(text or "").strip()]) if p]
        pieces += [(p, 1) for p in flagged]  # stored (with the title, so they stay findable) but never shown
        site = site or site_of(source)
        new_ids, new_texts = [], []
        for p, q in pieces:
            if kind in ("page", "doc") and len(p) < 24 and not q:
                continue
            h = hashlib.sha1(" ".join(tokens(p)).encode("utf-8")).hexdigest()
            cur = self.db.execute(
                "INSERT OR IGNORE INTO chunks(kind, source, title, site, text, hash, created, run_id, quarantined, meta) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (kind, source, title, site, p, h, time.time(), run_id, q, json.dumps(meta or {})))
            if cur.rowcount:
                new_ids.append(cur.lastrowid)
                new_texts.append(f"{title}\n{p}" if title else p)
        if new_ids:
            self._store_vectors(new_ids, new_texts)
        self.db.commit()
        return new_ids

    def _embed(self, texts: list[str]) -> tuple[str, list[list[float]]]:
        if not self._embedder_failed:
            try:
                return self.embedder.name, self.embedder.embed(texts)
            except Exception:
                self._embedder_failed = True  # e.g. Ollama stopped: keep working on the fallback
        return self.fallback.name, self.fallback.embed(texts)

    def _embed_query(self, query: str) -> tuple[str, list[float]]:
        """Embed a search query; the agent repeats the same query every step, so cache it."""
        key = (self.embedder_name, query)
        if key in self._qcache:
            return key[0], self._qcache[key]
        model, vec = self.fallback.name, None
        if not self._embedder_failed:
            try:
                model, vec = self.embedder.name, embed_queries(self.embedder, [query])[0]
            except Exception:
                self._embedder_failed = True
        if vec is None:
            model, vec = self.fallback.name, self.fallback.embed([query])[0]
        if len(self._qcache) > 256:
            self._qcache.clear()
        self._qcache[(model, query)] = normalise(vec)
        return model, self._qcache[(model, query)]

    @property
    def neural(self) -> bool:
        return not self.embedder_name.startswith("hashing")

    @property
    def dense_floor(self) -> float:
        """Cosine below which a passage is not shown to the agent unprompted. Calibrated on the demo data:
        with Qwen3-Embedding-0.6B relevant passages score 0.55-0.83 and unrelated ones 0.25-0.40."""
        return 0.45 if self.neural else 0.22

    def is_relevant(self, h: Hit) -> bool:
        """The gate for passages shown without being asked for. A neural embedder's cosine is the judge
        (one shared keyword is not enough); the hashing embedder is weaker, so a keyword match also counts."""
        cos = h.why.get("cosine", 0.0) or 0.0
        if self.neural:
            return cos >= self.dense_floor
        return bool(h.why.get("bm25_rank")) or cos >= self.dense_floor

    def _store_vectors(self, ids: list[int], texts: list[str]) -> None:
        model, vecs = self._embed(texts)
        self.db.executemany("INSERT OR REPLACE INTO vectors(chunk_id, model, vec) VALUES (?,?,?)",
                            [(i, model, to_blob(normalise(v))) for i, v in zip(ids, vecs)])

    def _backfill(self, model: str) -> None:
        """Embed chunks that have no vector for the current embedder (e.g. after switching embedders)."""
        rows = self.db.execute("SELECT id, title, text FROM chunks WHERE id NOT IN (SELECT chunk_id FROM vectors "
                               "WHERE model=?) LIMIT ?", (model, BACKFILL_LIMIT)).fetchall()
        if not rows:
            return
        got, vecs = self._embed([f"{r['title']}\n{r['text']}" if r["title"] else r["text"] for r in rows])
        self.db.executemany("INSERT OR REPLACE INTO vectors(chunk_id, model, vec) VALUES (?,?,?)",
                            [(r["id"], got, to_blob(normalise(v))) for r, v in zip(rows, vecs)])
        self.db.commit()

    def ingest_page(self, url: str, title: str, text: str, run_id: str = "") -> list[int]:
        return self.add("page", snapshot_to_text(text), source=url, title=title, site=site_of(url), run_id=run_id)

    def ingest_text(self, text: str, source: str, title: str = "", kind: str = "doc") -> list[int]:
        return self.add(kind, text, source=source, title=title or Path(source).name)

    def ingest_file(self, path: str | os.PathLike) -> list[int]:
        p = Path(path)
        suffix = p.suffix.lower()
        if suffix == ".pdf":
            try:
                from pypdf import PdfReader  # optional: pip install pypdf
            except ImportError as e:
                raise RuntimeError("Reading PDFs needs `pip install pypdf`.") from e
            text = "\n".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
        else:
            raw = p.read_text(encoding="utf-8", errors="replace")
            text = html_to_text(raw) if suffix in (".html", ".htm") else raw
        return self.ingest_text(text, source=p.name, title=p.stem.replace("_", " ").replace("-", " "))

    def ingest_path(self, path: str | os.PathLike,
                    exts: Iterable[str] = (".md", ".txt", ".html", ".htm", ".pdf", ".csv", ".json")) -> dict[str, int]:
        p = Path(path)
        files = [p] if p.is_file() else [f for f in sorted(p.rglob("*")) if f.is_file() and f.suffix.lower() in exts]
        return {str(f): len(self.ingest_file(f)) for f in files}

    def remember(self, fact: str, source: str = "agent", run_id: str = "") -> list[int]:
        return self.add("fact", fact, source=source, title="fact", site=site_of(source), run_id=run_id, chunk=False,
                        quarantine=False)

    def add_lesson(self, site: str, lesson: str, run_id: str = "", task: str = "", outcome: str = "") -> list[int]:
        return self.add("lesson", lesson, source=f"lesson:{site}", title=task[:160], site=site, run_id=run_id,
                        chunk=False, quarantine=False, meta={"outcome": outcome})

    def forget(self, kind: str | None = None, site: str | None = None, source: str | None = None) -> int:
        where, args = [], []
        for col, val in (("kind", kind), ("site", site), ("source", source)):
            if val:
                where.append(f"{col}=?")
                args.append(val)
        sql = "DELETE FROM chunks" + (" WHERE " + " AND ".join(where) if where else "")
        n = self.db.execute(sql, args).rowcount
        self.db.commit()
        return n

    # ------------------------------------------------------------------ reading
    def get(self, ref: Any) -> Hit | None:
        i = parse_ref(ref)
        if i is None:
            return None
        r = self.db.execute("SELECT * FROM chunks WHERE id=?", (i,)).fetchone()
        return self._hit(r) if r else None

    @staticmethod
    def _hit(r: sqlite3.Row, score: float = 0.0, why: dict | None = None) -> Hit:
        return Hit(id=r["id"], kind=r["kind"], source=r["source"], title=r["title"], site=r["site"], text=r["text"],
                   score=round(score, 5), quarantined=bool(r["quarantined"]), created=r["created"], why=why or {})

    def search(self, query: str, k: int = 5, kinds: Iterable[str] | None = None, site: str | None = None,
               include_quarantined: bool = False, exclude_sources: Iterable[str] = (),
               min_cosine: float = 0.05) -> list[Hit]:
        """Hybrid search: BM25 over FTS5 and cosine over vectors, fused with RRF, weighted by kind and recency."""
        kinds = [x for x in (kinds or KINDS) if x in KINDS]
        if not (query or "").strip() or not kinds:
            return []
        filt = [f"c.kind IN ({','.join('?' * len(kinds))})"]
        args: list[Any] = list(kinds)
        if site:
            filt.append("(c.site=? OR c.kind IN ('doc','fact'))")
            args.append(site)
        if not include_quarantined:
            filt.append("c.quarantined=0")
        excl = [s for s in exclude_sources if s]
        if excl:
            filt.append(f"c.source NOT IN ({','.join('?' * len(excl))})")
            args += excl
        where = " AND ".join(filt)
        lexical: list[int] = []
        fq = _fts_query(query)
        if fq:
            rows = self.db.execute(f"SELECT c.id FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid "
                                   f"WHERE chunks_fts MATCH ? AND {where} ORDER BY bm25(chunks_fts) LIMIT 50",
                                   [fq, *args]).fetchall()
            lexical = [r[0] for r in rows]
        model, qv = self._embed_query(query)
        self._backfill(model)
        rows = self.db.execute(f"SELECT c.id, v.vec FROM chunks c JOIN vectors v ON v.chunk_id=c.id AND v.model=? "
                               f"WHERE {where}", [model, *args]).fetchall()
        sims = sorted(((dot(qv, from_blob(r[1])), r[0]) for r in rows), reverse=True)[:50]
        dense = [i for s, i in sims if s >= min_cosine]
        cos = {i: s for s, i in sims}
        fused: dict[int, float] = {}
        for ranking in (lexical, dense):
            for rank, i in enumerate(ranking):
                fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
        if not fused:
            return []
        now = time.time()
        hits = []
        for i, s in fused.items():
            r = self.db.execute("SELECT * FROM chunks WHERE id=?", (i,)).fetchone()
            recency = 0.5 ** (max(0.0, now - r["created"]) / 86400 / HALF_LIFE_DAYS)
            score = s * KIND_WEIGHT.get(r["kind"], 1.0) * (0.85 + 0.15 * recency)
            hits.append(self._hit(r, score * 1000, {
                "bm25_rank": lexical.index(i) + 1 if i in lexical else None,
                "dense_rank": dense.index(i) + 1 if i in dense else None,
                "cosine": round(cos.get(i, 0.0), 3), "embedder": model}))
        hits.sort(key=lambda h: -h.score)
        return hits[:k]

    def quarantined_matches(self, query: str, k: int = 3, exclude_sources: Iterable[str] = (),
                            min_cosine: float | None = None) -> list[Hit]:
        """Quarantined passages that a search would have surfaced (shown as 'blocked' in Mission Control).
        Only passages that clear the same relevance bar as normal results count."""
        floor = self.dense_floor if min_cosine is None else min_cosine
        hits = self.search(query, k=k * 4, kinds=("page", "doc"), include_quarantined=True,
                           exclude_sources=exclude_sources, min_cosine=floor)
        return [h for h in hits if h.quarantined and self.is_relevant(h)][:k]

    def lessons_for(self, site: str, task: str, k: int = 3) -> list[Hit]:
        """Lessons recorded for this site, most similar to the task first (no similarity cut-off)."""
        if not site:
            return []
        rows = self.db.execute("SELECT * FROM chunks WHERE kind='lesson' AND site=? ORDER BY created DESC LIMIT 200",
                               (site,)).fetchall()
        if not rows:
            return []
        model, qv = self._embed_query(task or site)
        self._backfill(model)
        ids = [r["id"] for r in rows]
        vecs = {r[0]: from_blob(r[1]) for r in self.db.execute(
            f"SELECT chunk_id, vec FROM vectors WHERE model=? AND chunk_id IN ({','.join('?' * len(ids))})",
            [model, *ids])}
        scored = [(dot(qv, vecs[r["id"]]) if r["id"] in vecs else 0.0, r) for r in rows]
        scored.sort(key=lambda x: -x[0])
        return [self._hit(r, s * 1000, {"cosine": round(s, 3), "embedder": model}) for s, r in scored[:k]]

    def documents(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(
            "SELECT kind, source, title, COUNT(*) AS chunks, SUM(quarantined) AS quarantined, MAX(created) AS added "
            "FROM chunks WHERE kind IN ('doc','page') GROUP BY kind, source ORDER BY added DESC")]

    def export(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT id, kind, source, title, site, text, created, run_id, "
                                                 "quarantined FROM chunks ORDER BY id")]

    def stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {k: 0 for k in KINDS}
        for r in self.db.execute("SELECT kind, COUNT(*) FROM chunks GROUP BY kind"):
            out[r[0]] = r[1]
        out["quarantined"] = self.db.execute("SELECT COUNT(*) FROM chunks WHERE quarantined=1").fetchone()[0]
        out["sites"] = [r[0] for r in self.db.execute("SELECT DISTINCT site FROM chunks WHERE site!='' ORDER BY site")]
        out["embedders"] = [r[0] for r in self.db.execute("SELECT DISTINCT model FROM vectors ORDER BY model")]
        out["embedder"] = self.embedder_name
        out["path"] = self.path
        return out

    def close(self) -> None:
        self.db.close()


def format_hits(hits: list[Hit], max_chars: int = 1600, per_hit: int = 400) -> str:
    """Render retrieved memory for the prompt, with refs the model can cite."""
    out, used = [], 0
    for h in hits:
        src = f"lesson for {h.site}" if h.kind == "lesson" else h.source
        body = " ".join(h.text.split())
        if len(body) > per_hit:
            body = body[:per_hit - 1] + "…"
        line = f"[{h.ref}] ({h.kind}, {src}) {body}"
        if out and used + len(line) > max_chars:
            break
        out.append(line)
        used += len(line)
    return "\n".join(out)
