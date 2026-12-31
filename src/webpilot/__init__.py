"""WebPilot: a browser agent with long-term memory.

An LLM (a local Qwen3 through Ollama, or Claude) completes a task in a real browser. Each step it
sees a compact accessibility-tree snapshot of the page, the passages from its memory that matter for
the task, and lessons from earlier runs on the site, and it calls exactly one tool. Memory is a local
hybrid RAG store (SQLite FTS5 + Qwen3-Embedding vectors) that quarantines injected instructions.
"""

from .types import RunResult, ToolCall, Usage

__all__ = ["Agent", "AgentConfig", "Memory", "RunResult", "ToolCall", "Usage", "make_llm"]
__version__ = "0.2.0"


def __getattr__(name):  # lazy imports keep `import webpilot` light
    if name in ("Agent", "AgentConfig"):
        from .agent import loop

        return getattr(loop, name)
    if name == "make_llm":
        from .llm import make_llm

        return make_llm
    if name == "Memory":
        from .memory import Memory

        return Memory
    raise AttributeError(name)
