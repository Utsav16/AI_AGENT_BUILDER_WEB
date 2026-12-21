"""WebPilot: a small, safety-first browser agent.

An LLM completes a task in a real browser. Each step it sees a compact accessibility-tree
snapshot of the page (plus an optional screenshot) and calls exactly one tool.
"""

from .types import RunResult, ToolCall, Usage

__all__ = ["Agent", "AgentConfig", "RunResult", "ToolCall", "Usage", "make_llm"]
__version__ = "0.1.0"


def __getattr__(name):  # lazy imports keep `import webpilot` light
    if name in ("Agent", "AgentConfig"):
        from .agent import loop

        return getattr(loop, name)
    if name == "make_llm":
        from .llm import make_llm

        return make_llm
    raise AttributeError(name)
