"""Embedders for the memory. Dense vectors come from Ollama (Qwen3-Embedding) when it is running;
the hashing embedder is a dependency-free fallback that keeps retrieval working everywhere (CI, no GPU)."""

from __future__ import annotations

import hashlib
import math
import re
from array import array
from typing import Protocol

WORD = re.compile(r"[^\W_]+", re.UNICODE)
STOP = frozenset("""a an and are as at be been but by can could did do does for from had has have how i if in into is it
its me my no not of on or our please should so than that the their them then there these they this to us was we were
what when where which who will with would you your yes about after before also just only out over under up very via per
tell find give get show""".split())


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def embed_queries(embedder: Embedder, texts: list[str]) -> list[list[float]]:
    """Queries may need a different form from documents (Qwen3-Embedding takes an instruction)."""
    fn = getattr(embedder, "embed_query", None)
    return fn(texts) if fn else embedder.embed(texts)


def tokens(text: str) -> list[str]:
    return [t.lower() for t in WORD.findall(text or "")]


class HashingEmbedder:
    """Feature hashing of word unigrams, bigrams and character trigrams, L2-normalised.

    Deterministic across processes (blake2b, not Python's salted hash). Captures lexical overlap and
    some morphology; not as good as a neural embedder, but it costs nothing and never fails.
    """

    def __init__(self, dim: int = 384):
        self.dim = dim
        self.name = f"hashing-{dim}"

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        toks = tokens(text)
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        for t in toks:
            padded = f"#{t}#"
            feats += [padded[i:i + 3] for i in range(max(1, len(padded) - 2))]
        for f in feats:
            h = hashlib.blake2b(f.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % self.dim
            sign = 1.0 if h[4] & 1 else -1.0
            v[idx] += sign
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


def to_blob(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def from_blob(blob: bytes) -> array:
    a = array("f")
    a.frombytes(blob)
    return a


def normalise(vec) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


def dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))
