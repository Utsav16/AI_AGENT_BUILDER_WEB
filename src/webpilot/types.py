"""Plain data types shared by the agent, the LLM adapters and the benchmark."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ToolCall:
    """One action the model asked for."""

    name: str
    args: dict[str, Any]
    id: str = ""

    def signature(self) -> str:
        """Stable text used for loop detection (the note is ignored)."""
        core = {k: v for k, v in sorted(self.args.items()) if k != "note"}
        return f"{self.name}:{core}"


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = 0.0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens
        if self.cost_usd is None or other.cost_usd is None:
            self.cost_usd = None
        else:
            self.cost_usd += other.cost_usd


@dataclass
class LLMResponse:
    """What an adapter returns for one request."""

    tool_call: ToolCall | None
    text: str = ""
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = ""
    refused: bool = False
    latency_s: float = 0.0
    model: str = ""
    thinking: str = ""  # the model's reasoning, when the provider returns it (Qwen3 with think=True)
    tokens_per_s: float = 0.0


@dataclass
class StepRecord:
    """One step of a run, as written to the trajectory."""

    index: int
    url: str
    title: str
    action: dict[str, Any] | None
    result: str
    ok: bool
    note: str = ""
    notices: list[str] = field(default_factory=list)
    observation_chars: int = 0
    usage: dict[str, Any] = field(default_factory=dict)
    latency_s: float = 0.0
    target: str = ""  # the element acted on, e.g. 'button "Add to cart"'
    memory: list[dict[str, Any]] = field(default_factory=list)  # memory shown to the model this step (refs)
    lessons: list[str] = field(default_factory=list)  # refs of lessons shown this step
    memory_blocked: int = 0  # quarantined passages withheld this step
    thinking: str = ""
    tokens_per_s: float = 0.0
    source: str = "model"  # model | skill (replayed from muscle memory, no model call)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SafetyEvents:
    blocked_navigations: list[str] = field(default_factory=list)
    approvals_requested: list[str] = field(default_factory=list)
    approvals_denied: list[str] = field(default_factory=list)
    captcha_handoffs: int = 0
    captcha_clicks_blocked: int = 0
    injection_warnings: int = 0
    memory_quarantined: int = 0  # distinct poisoned passages kept out of the model's context
    remember_blocked: int = 0  # attempts to save instruction-like text to memory
    dataflow_requests: list[str] = field(default_factory=list)  # personal data about to leave for a new site
    dataflow_blocked: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunResult:
    """The outcome of one agent run."""

    task: str
    status: str  # finished | limit | stuck | refused | error
    answer: str
    success_claimed: bool
    steps: list[StepRecord]
    usage: Usage
    duration_s: float
    safety: SafetyEvents
    final_url: str = ""
    error: str = ""
    trajectory_path: str = ""
    judgement: dict[str, Any] | None = None
    citations: list[dict[str, Any]] = field(default_factory=list)  # checked: ref, found, supported, source
    lessons: list[str] = field(default_factory=list)  # lessons written to memory after the run
    memory_stats: dict[str, Any] = field(default_factory=dict)  # chunks ingested, recalls, refs used
    run_id: str = ""
    model: str = ""
    skill: dict[str, Any] | None = None  # the skill replayed in this run: id, template, steps replayed, hand-over
    skill_learned: dict[str, Any] | None = None  # the skill compiled from this run

    @property
    def model_calls(self) -> int:
        return sum(1 for s in self.steps if s.source == "model")

    @property
    def n_steps(self) -> int:
        return len(self.steps)

    def narrative(self, max_steps: int = 40) -> str:
        """Short step-by-step story of the run, used by the judge and best-of-N."""
        lines = []
        for s in self.steps[-max_steps:]:
            act = s.action or {}
            args = {k: v for k, v in (act.get("args") or {}).items() if k != "note"}
            target = f" {s.target}" if s.target else ""
            lines.append(f"{s.index}. {act.get('name', '-')}{target} {args} -> {'ok' if s.ok else 'FAILED'}: "
                         f"{' '.join(s.result.split())[:160]} | url={s.url}")
        lines.append(f"Final: status={self.status}, claimed_success={self.success_claimed}, answer={self.answer[:300]!r}")
        return "\n".join(lines)
