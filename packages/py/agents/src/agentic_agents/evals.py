"""``just eval``: run every agent's eval dataset and write a report.

Runs in memory (no database). With no ``LLM_MODEL_*`` configured the models
resolve to FakeProvider, which is what CI uses; set them to evaluate against
real providers. Exits non zero when the pass rate is below ``--threshold``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import httpx

from agentic_agents.registry import EVAL_DATASETS, build_agent_registry, build_tool_registry
from agentic_agents.samples import SAMPLE_DOCUMENTS
from agentic_core.net import EgressPolicy
from agentic_core.settings import Settings, get_settings
from agentic_runtime.agent import AgentDefinition, RunLimits
from agentic_runtime.evals import (
    Contains,
    EvalCase,
    EvalReport,
    EvalResult,
    LLMJudge,
    SchemaValid,
    Scorer,
    ToolsUsed,
    load_cases,
    run_agent_case,
    run_eval,
    write_report,
)
from agentic_runtime.llm.fake import FakeProvider
from agentic_runtime.llm.registry import ModelRegistry
from agentic_runtime.retrieval import InMemoryRetriever

JUDGE_RUBRIC = (
    "The answer must be supported by the reference answer or the retrieved sources, be "
    "directly responsive to the question and must not invent facts. Deduct for missing "
    "citations."
)


class _MemoryNotes:
    def __init__(self) -> None:
        self.saved: list[tuple[str, str]] = []

    async def save(self, title: str, content: str) -> str:
        self.saved.append((title, content))
        return f"note-{len(self.saved)}"


def _corpus() -> list[tuple[str, str]]:
    """One retrievable passage per Markdown section of the sample documents."""
    passages: list[tuple[str, str]] = []
    for filename, text in SAMPLE_DOCUMENTS:
        title = text.splitlines()[0].lstrip("# ").strip() or filename
        for section in text.split("\n## ")[1:]:
            passages.append((title, section.strip()))
    return passages


async def evaluate_agent(
    agent: AgentDefinition, settings: Settings, models: ModelRegistry, *, judge: bool
) -> EvalReport:
    route = models.route(agent.model)
    tools = build_tool_registry()
    limits = RunLimits(
        max_steps=settings.run_max_steps,
        max_tokens=settings.run_max_tokens,
        max_cost_usd=settings.run_max_cost_usd,
    )
    scorers: list[Scorer] = [Contains(), ToolsUsed()]
    if agent.output_model is not None:
        scorers.append(SchemaValid(agent.output_model))
    if judge:
        scorers.append(LLMJudge(models.route("reasoning"), JUDGE_RUBRIC))

    async with httpx.AsyncClient(timeout=20) as http:
        services = {
            "retriever": InMemoryRetriever(_corpus()),
            "notes": _MemoryNotes(),
            "egress": EgressPolicy(settings.http_tool_egress_allowlist),
            "http": http,
        }

        async def run_case(case: EvalCase) -> EvalResult:
            return await run_agent_case(
                case,
                agent=agent,
                model=route,
                tools=tools,
                limits=limits,
                services=services,
                prompt_variables={"tenant_name": "Eval Tenant"},
            )

        return await run_eval(
            agent=agent.slug,
            models=[str(ref) for ref in models.refs(agent.model)],
            cases=load_cases(EVAL_DATASETS[agent.slug]),
            scorers=scorers,
            run_case=run_case,
        )


async def _main(arguments: argparse.Namespace) -> int:  # pragma: no cover - CLI
    settings = get_settings()
    # No artificial streaming delay: evals should run as fast as the model allows.
    models = ModelRegistry(settings, providers={"fake": FakeProvider()})
    agents = build_agent_registry()
    selected = [agents.require(arguments.agent)] if arguments.agent else agents.all()
    judge = arguments.judge or (arguments.judge is None and not models.uses_fake)
    failed = False
    try:
        for agent in selected:
            if agent.slug not in EVAL_DATASETS:
                print(f"{agent.slug}: no eval dataset, skipping")  # noqa: T201
                continue
            report = await evaluate_agent(agent, settings, models, judge=judge)
            json_path, markdown_path = write_report(report, Path(arguments.output))
            print(report.to_markdown())  # noqa: T201
            print(f"report: {markdown_path} ({json_path.name})")  # noqa: T201
            failed |= report.pass_rate < arguments.threshold
    finally:
        await models.aclose()
    return 1 if failed else 0


def main() -> None:  # pragma: no cover - CLI
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", help="agent slug (default: all agents with a dataset)")
    parser.add_argument("--threshold", type=float, default=1.0, help="minimum pass rate (0..1)")
    parser.add_argument("--output", default="reports/evals", help="report directory")
    parser.add_argument(
        "--judge",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="add the LLM judge scorer (default: on with real providers, off with FakeProvider)",
    )
    sys.exit(asyncio.run(_main(parser.parse_args())))


if __name__ == "__main__":
    main()
