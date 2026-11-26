"""Evaluation harness: run a dataset of cases against an agent and score it.

Runs fully in memory (no database), against whatever the model registry
resolves to: ``FakeProvider`` in CI, real providers when ``LLM_MODEL_*`` is
set. Scorers are pluggable; implement :class:`Scorer` to add one.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError

from agentic_core.clock import utcnow
from agentic_runtime.agent import AgentDefinition, RunLimits
from agentic_runtime.errors import InvalidOutputError, ProviderError
from agentic_runtime.guardrails import GuardrailPipeline
from agentic_runtime.llm.route import ModelRoute
from agentic_runtime.llm.schema import parse_structured
from agentic_runtime.llm.types import ChatMessage, ChatRequest
from agentic_runtime.loop import AgentRunner
from agentic_runtime.memory_store import InMemoryRunStore
from agentic_runtime.prompts import render_prompt
from agentic_runtime.state import ListEventSink
from agentic_runtime.tools.base import ToolContext, ToolRegistry
from agentic_schemas.enums import ApprovalStatus, RunStatus
from agentic_schemas.events import UsageTotals


class EvalCase(BaseModel):
    id: str
    input: str
    expected: str | None = None
    expected_contains: list[str] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)


class EvalResult(BaseModel):
    case_id: str
    status: RunStatus
    answer: str = ""
    output: dict[str, Any] | None = None
    tools_called: list[str] = Field(default_factory=list)
    #: Successful tool results the agent saw, so a judge can check grounding.
    sources: list[str] = Field(default_factory=list)
    usage: UsageTotals = Field(default_factory=UsageTotals)
    latency_ms: int = 0
    error: str | None = None


class Score(BaseModel):
    scorer: str
    value: float = Field(ge=0.0, le=1.0)
    passed: bool
    detail: str = ""


class Scorer(Protocol):
    name: str

    async def score(self, case: EvalCase, result: EvalResult) -> Score: ...


def _normalise(text: str) -> str:
    return " ".join(text.lower().split())


class ExactMatch:
    name = "exact_match"

    async def score(self, case: EvalCase, result: EvalResult) -> Score:
        if case.expected is None:
            return Score(scorer=self.name, value=1.0, passed=True, detail="no expectation")
        matched = _normalise(result.answer) == _normalise(case.expected)
        return Score(scorer=self.name, value=float(matched), passed=matched)


class Contains:
    """Every ``expected_contains`` phrase appears in the answer (case insensitive)."""

    name = "contains"

    async def score(self, case: EvalCase, result: EvalResult) -> Score:
        if not case.expected_contains:
            return Score(scorer=self.name, value=1.0, passed=True, detail="no expectation")
        answer = _normalise(result.answer)
        missing = [phrase for phrase in case.expected_contains if _normalise(phrase) not in answer]
        value = 1 - len(missing) / len(case.expected_contains)
        return Score(
            scorer=self.name,
            value=value,
            passed=not missing,
            detail=f"missing: {missing}" if missing else "",
        )


class SchemaValid:
    """The run produced structured output that validates against ``model``."""

    name = "schema_valid"

    def __init__(self, model: type[BaseModel]) -> None:
        self._model = model

    async def score(self, case: EvalCase, result: EvalResult) -> Score:
        try:
            self._model.model_validate(result.output)
        except ValidationError as exc:
            return Score(scorer=self.name, value=0.0, passed=False, detail=str(exc)[:300])
        return Score(scorer=self.name, value=1.0, passed=True)


class ToolsUsed:
    name = "tools_used"

    async def score(self, case: EvalCase, result: EvalResult) -> Score:
        if not case.expected_tools:
            return Score(scorer=self.name, value=1.0, passed=True, detail="no expectation")
        missing = [name for name in case.expected_tools if name not in result.tools_called]
        value = 1 - len(missing) / len(case.expected_tools)
        return Score(
            scorer=self.name,
            value=value,
            passed=not missing,
            detail=f"not called: {missing}" if missing else "",
        )


class _Verdict(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    reason: str = ""


_JUDGE_SOURCE_CHARS = 4000


class LLMJudge:
    """Ask a model to grade the answer against a rubric. Returns a 0..1 score."""

    name = "llm_judge"

    def __init__(self, judge: ModelRoute, rubric: str, *, threshold: float = 0.6) -> None:
        self._judge = judge
        self._rubric = rubric
        self._threshold = threshold

    async def score(self, case: EvalCase, result: EvalResult) -> Score:
        sources = "\n\n".join(
            f"[{index}] {source[:_JUDGE_SOURCE_CHARS]}"
            for index, source in enumerate(result.sources, start=1)
        )
        prompt = (
            f"Rubric:\n{self._rubric}\n\nQuestion:\n{case.input}\n\n"
            f"Reference answer:\n{case.expected or '(none given; grade against the sources)'}\n\n"
            f"Sources the agent retrieved:\n{sources or '(none)'}\n\n"
            f"Answer to grade:\n{result.answer}"
        )
        try:
            response = await self._judge.complete(
                ChatRequest(
                    messages=[
                        ChatMessage.system(
                            "You are a strict evaluator. Grade the answer against the rubric. "
                            "Respond with JSON: a 'score' between 0 and 1 and a short 'reason'."
                        ),
                        ChatMessage.user(prompt),
                    ],
                    max_output_tokens=1024,
                    response_schema=_Verdict.model_json_schema(),
                    response_schema_name="verdict",
                )
            )
            verdict = parse_structured(response.content, _Verdict)
        except (ProviderError, InvalidOutputError) as exc:
            return Score(
                scorer=self.name, value=0.0, passed=False, detail=f"judge failed: {exc.detail}"
            )
        return Score(
            scorer=self.name,
            value=verdict.score,
            passed=verdict.score >= self._threshold,
            detail=verdict.reason[:300],
        )


class CaseReport(BaseModel):
    case: EvalCase
    result: EvalResult
    scores: list[Score]

    @property
    def passed(self) -> bool:
        return self.result.status == RunStatus.COMPLETED and all(s.passed for s in self.scores)


class EvalReport(BaseModel):
    agent: str
    models: list[str]
    started_at: datetime
    duration_ms: int
    cases: list[CaseReport]

    @property
    def pass_rate(self) -> float:
        return sum(c.passed for c in self.cases) / len(self.cases) if self.cases else 0.0

    def means(self) -> dict[str, float]:
        totals: dict[str, list[float]] = {}
        for case in self.cases:
            for score in case.scores:
                totals.setdefault(score.scorer, []).append(score.value)
        return {name: sum(values) / len(values) for name, values in totals.items()}

    def to_markdown(self) -> str:
        lines = [
            f"# Eval report: {self.agent}",
            "",
            f"- Models: {', '.join(self.models)}",
            f"- Started: {self.started_at.isoformat(timespec='seconds')}",
            f"- Cases: {len(self.cases)}, pass rate **{self.pass_rate:.0%}**",
            "",
            "| Scorer | Mean |",
            "|---|---|",
            *[f"| {name} | {mean:.2f} |" for name, mean in sorted(self.means().items())],
            "",
            "| Case | Result | Status | Tokens | Latency | Notes |",
            "|---|---|---|---|---|---|",
        ]
        for case in self.cases:
            notes = "; ".join(
                f"{s.scorer}: {s.detail}" for s in case.scores if not s.passed and s.detail
            )
            lines.append(
                f"| {case.case.id} | {'PASS' if case.passed else 'FAIL'} | "
                f"{case.result.status.value} | {case.result.usage.total_tokens} | "
                f"{case.result.latency_ms} ms | {notes or case.result.error or ''} |"
            )
        return "\n".join(lines) + "\n"


def load_cases(path: Path) -> list[EvalCase]:
    """Read a JSON Lines dataset (one :class:`EvalCase` per line)."""
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        try:
            cases.append(EvalCase.model_validate_json(line))
        except ValidationError as exc:
            raise ValueError(f"{path}:{number}: invalid eval case: {exc}") from exc
    return cases


async def run_agent_case(
    case: EvalCase,
    *,
    agent: AgentDefinition,
    model: ModelRoute,
    tools: ToolRegistry,
    limits: RunLimits,
    services: Mapping[str, object] | None = None,
    prompt_variables: Mapping[str, Any] | None = None,
    auto_approve: bool = True,
) -> EvalResult:
    """Run one case through the real loop with an in memory store."""
    store = InMemoryRunStore()
    events = ListEventSink()
    run_id = store.create_run(
        case.input, system_prompt=render_prompt(agent.prompt.template, prompt_variables or {})
    )
    permissions = frozenset(
        tool.required_permission for tool in tools.select(agent.tools) if tool.required_permission
    )
    started = time.perf_counter()
    status = RunStatus.QUEUED
    for _ in range(limits.max_steps + 1):
        runner = AgentRunner(
            agent=agent,
            model=model,
            tools=tools,
            store=store,
            events=events,
            limits=limits,
            guardrails=GuardrailPipeline(),
            tool_context=ToolContext(
                run_id=run_id, permissions=permissions, services=services or {}
            ),
        )
        status = (await runner.run(run_id)).status
        if status != RunStatus.AWAITING_APPROVAL:
            break
        snapshot = await store.load(run_id)
        for call_id, approval in snapshot.approvals.items():
            if approval.status == ApprovalStatus.PENDING:
                store.decide(run_id, call_id, approve=auto_approve)
    snapshot = await store.load(run_id)
    record = store.record(run_id)
    answer = next(
        (
            m.content
            for m in reversed(snapshot.messages)
            if m.role.value == "assistant" and m.content
        ),
        "",
    )
    return EvalResult(
        case_id=case.id,
        status=status,
        answer=answer,
        output=snapshot.output,
        tools_called=[result.name for result in record.tool_results],
        sources=[result.content for result in record.tool_results if not result.is_error],
        usage=snapshot.usage,
        latency_ms=int((time.perf_counter() - started) * 1000),
        error=record.error_message,
    )


async def run_eval(
    *,
    agent: str,
    models: Sequence[str],
    cases: Sequence[EvalCase],
    scorers: Sequence[Scorer],
    run_case: Callable[[EvalCase], Awaitable[EvalResult]],
    concurrency: int = 4,
) -> EvalReport:
    started_at = utcnow()
    started = time.perf_counter()
    gate = asyncio.Semaphore(concurrency)

    async def evaluate(case: EvalCase) -> CaseReport:
        async with gate:
            result = await run_case(case)
        scores = [await scorer.score(case, result) for scorer in scorers]
        return CaseReport(case=case, result=result, scores=scores)

    reports = await asyncio.gather(*(evaluate(case) for case in cases))
    return EvalReport(
        agent=agent,
        models=list(models),
        started_at=started_at,
        duration_ms=int((time.perf_counter() - started) * 1000),
        cases=list(reports),
    )


def write_report(report: EvalReport, directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / f"eval-{report.agent}.json"
    markdown_path = directory / f"eval-{report.agent}.md"
    payload = {
        **report.model_dump(mode="json"),
        "pass_rate": report.pass_rate,
        "means": report.means(),
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    markdown_path.write_text(report.to_markdown(), encoding="utf-8")
    return json_path, markdown_path
