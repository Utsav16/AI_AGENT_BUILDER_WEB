"""Write each run as JSON lines, with secrets redacted, so runs can be replayed in a report."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Callable


class TrajectoryWriter:
    def __init__(self, directory: str, redact: Callable[[str], str]):
        os.makedirs(directory, exist_ok=True)
        self.directory = directory
        self.path = os.path.join(directory, "trajectory.jsonl")
        self.redact = redact
        self._f = open(self.path, "w", encoding="utf-8")

    def _scrub(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.redact(obj)
        if isinstance(obj, dict):
            return {k: self._scrub(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self._scrub(v) for v in obj]
        return obj

    def write(self, kind: str, **data: Any) -> None:
        rec = {"type": kind, "t": round(time.time(), 3), **data}
        self._f.write(json.dumps(self._scrub(rec), ensure_ascii=False) + "\n")
        self._f.flush()

    def save_image(self, name: str, b64: str) -> str:
        import base64

        p = os.path.join(self.directory, name)
        with open(p, "wb") as f:
            f.write(base64.b64decode(b64))
        return p

    def close(self) -> None:
        try:
            self._f.close()
        except Exception:
            pass


def read_trajectory(path: str) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
