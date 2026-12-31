"""Long-term memory for WebPilot: a local RAG store shared by the agent, the CLI and Mission Control.

- Knowledge base: your files (`webpilot kb add notes/`), retrieved when a task needs them.
- Web memory: pages the agent has read, searchable in later runs.
- Lessons: recipes from successful runs and post-mortems from failed ones, shown on the same site.
- Facts: things the agent was asked to remember.

Hybrid retrieval (SQLite FTS5 BM25 + Qwen3-Embedding vectors via Ollama, fused with RRF), checked
citations, and quarantine of injected instructions so memory cannot be poisoned.
"""

from __future__ import annotations

import os
from pathlib import Path

from .embed import Embedder, HashingEmbedder
from .store import KINDS, SCOPES, Hit, Memory, format_hits, site_of

__all__ = ["Embedder", "HashingEmbedder", "Hit", "KINDS", "Memory", "SCOPES", "default_memory_path", "format_hits",
           "make_embedder", "open_memory", "site_of"]


def default_memory_path() -> str:
    home = os.environ.get("WEBPILOT_HOME") or str(Path.home() / ".webpilot")
    return str(Path(home) / "memory.db")


def make_embedder(spec: str = "auto", host: str | None = None) -> Embedder:
    """auto = Qwen3-Embedding through Ollama when it is installed, else the hashing embedder."""
    spec = (spec or "auto").strip()
    if spec in ("hashing", "hash", "none"):
        return HashingEmbedder()
    from ..llm.ollama import DEFAULT_EMBED_MODEL, OllamaEmbedder, ollama_status

    if spec.startswith("ollama:"):
        return OllamaEmbedder(spec.split(":", 1)[1] or DEFAULT_EMBED_MODEL, host=host)
    st = ollama_status(host)
    if st["running"]:
        emb = [m for m in st["models"] if "embedding" in m or "embed" in m]
        pref = [m for m in emb if m.startswith("qwen3-embedding")]
        if pref or emb:
            name = (pref or emb)[0]
            return OllamaEmbedder(name[:-7] if name.endswith(":latest") else name, host=host)
    return HashingEmbedder()


def open_memory(path: str | None = None, embed: str = "auto", host: str | None = None) -> Memory:
    return Memory(path or default_memory_path(), embedder=make_embedder(embed, host))
