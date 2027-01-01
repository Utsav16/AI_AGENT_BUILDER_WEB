"""Skills: procedural memory compiled from successful runs ("muscle memory").

A successful run is compiled into a parameterised action sequence written against element roles and
names, not the per-step numbers. When a new task matches a skill, `SkillPolicy` replays the steps
directly: no model call per step, so a job that took minutes on a CPU takes seconds. The model is
called only for what a skill can't know (steps that depended on other data, and the final answer),
and it takes over the moment the page stops matching. Every replayed action still goes through the
agent's safety layers, because the policy only proposes tool calls.
"""

from .policy import SkillPolicy
from .skill import Skill, SkillStep, SkillStore, compile_skill

__all__ = ["Skill", "SkillPolicy", "SkillStep", "SkillStore", "compile_skill"]
