"""The agent: loop, tools, prompts, safety layers, judge and trajectories (imported lazily)."""

__all__ = ["Agent", "AgentConfig", "CallbackApprover", "CallbackHuman", "FixedApprover", "NoHuman", "StdinApprover",
           "StdinHuman", "TOOLS"]


def __getattr__(name):
    if name in ("Agent", "AgentConfig"):
        from . import loop

        return getattr(loop, name)
    if name == "TOOLS":
        from .tools import TOOLS

        return TOOLS
    if name in __all__:
        from . import safety

        return getattr(safety, name)
    raise AttributeError(name)
