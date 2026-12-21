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

    @property
    def n_steps(self) -> int:
        return len(self.steps)

    def narrative(self, max_steps: int = 40) -> str:
        """Short step-by-step story of the run, used by the judge and best-of-N."""
        lines = []
        for s in self.steps[-max_steps:]:
            act = s.action or {}
            args = {k: v for k, v in (act.get("args") or {}).items() if k != "note"}
            lines.append(f"{s.index}. {act.get('name', '-')} {args} -> {'ok' if s.ok else 'FAILED'}: "
                         f"{s.result[:160]} | url={s.url}")
        lines.append(f"Final: status={self.status}, claimed_success={self.success_claimed}, answer={self.answer[:300]!r}")
        return "\n".join(lines)
