# Extending the platform

Numbered recipes. Paths are real. Finish each with `just lint && just typecheck && just test`.

## Add an agent

1. Copy `packages/py/agents/src/agentic_agents/research_assistant/` to a new folder, e.g.
   `support_agent/`.
2. In its `agent.py` define the `PromptTemplate`, optional output model and the
   `AgentDefinition` (`slug`, `model` logical name, `tools` allowlist, `output_model`).
3. Add an `evals.jsonl` dataset next to it (one `EvalCase` per line).
4. Register it in `packages/py/agents/src/agentic_agents/registry.py`: add the agent to
   `AGENTS`, its tools to `AGENT_TOOLS`, its dataset to `EVAL_DATASETS`.
5. Run `just eval`, then `just seed` (or restart `just dev`): the release bootstrap syncs
   the agent into every tenant's `agents` table.
6. In the web app the agent slug is chosen in `apps/web/src/features/chat/chat-page.tsx`
   (`AGENT`); list `/api/v1/agents` to offer a picker.

## Add a tool

1. Write an async function decorated with `@tool` (see
   `packages/py/runtime/src/agentic_runtime/tools/base.py`). Arguments come from one
   Pydantic model or from type hints; an argument typed `ToolContext` receives the caller.
2. Set `requires_approval=True` and `idempotent=False` if it changes anything outside the
   run, and `permission="resource:action"` if only some users may trigger it.
3. Need a database, HTTP client or other service? Define a small `Protocol`, fetch it with
   `ctx.service("name", Protocol)`, and provide the implementation in
   `RunExecutor._engine` (`packages/py/services/src/agentic_services/runs/executor.py`).
4. Register it in `agentic_agents/registry.py` (`AGENT_TOOLS`) and add its name to the
   `tools` tuple of every agent allowed to use it.
5. Test it with the in memory harness: `agentic_testing.runtime.Harness` (examples in
   `packages/py/runtime/tests/test_loop.py`).

## Add an LLM provider

1. Create `packages/py/runtime/src/agentic_runtime/llm/<name>.py` with a class deriving
   from `BaseProvider`. Implement `stream()` (yield `TextDelta`s then one `ResponseDone`)
   or `complete()`, and `embed()` if it has embeddings. Raise `ProviderError` with
   `retryable` set correctly; do not retry inside the provider.
2. Add a factory and the name to `PROVIDER_FACTORIES` in `llm/registry.py`, and the name
   to `PROVIDER_NAMES` in `packages/py/core/src/agentic_core/settings.py`.
3. Add its credentials to `Settings` and `.env.example`.
4. Use it: `LLM_MODEL_DEFAULT=<name>:<model id>`. No other code changes.

Many servers need no new provider: anything OpenAI compatible works with
`LLM_MODEL_DEFAULT=openai:<model>` and `OPENAI_BASE_URL`.

## Change the embedding size

The vector column is 1024 wide (ADR 0007). To change it: update `EMBEDDING_DIMENSIONS` in
`packages/py/db/src/agentic_db/models/rag.py`, run `just migration name="resize embeddings"`,
set `EMBEDDING_DIMENSIONS` in the environment, deploy, then re-ingest documents
(`POST /api/v1/documents/{id}/reingest`).

## Add an MCP server

1. Add it to `MCP_SERVERS` (JSON list) in the environment:
   `[{"name":"crm","transport":"http","url":"https://mcp.internal/mcp"}]` or
   `{"name":"files","transport":"stdio","command":"...","args":[...]}`.
2. Restart API and worker. Tools appear as `mcp__<server>__<tool>` in `GET /api/v1/tools`.
3. Add those names to the `tools` allowlist of the agents that may use them.
4. MCP tools require approval by default; set `"requires_approval": false` per server only
   for read only servers you trust.

## Plug in another agent framework

Implement `AgentEngine` from `packages/py/runtime/src/agentic_runtime/engines.py` (its
docstring lists the five rules an engine must follow), register a factory with
`ctx.engines.register("langgraph", factory)` in
`packages/py/services/src/agentic_services/context.py`, and set `engine="langgraph"` on
the agent definition. Persistence, streaming, approvals and tracing keep working because
the engine uses the same `RunStore` and `EventSink`.

## Add a frontend screen

1. Create the component under `apps/web/src/features/`. Fetch with TanStack Query and
   functions from `@agentic/api-client`; build with components from `@agentic/ui`.
2. Add a route in `apps/web/src/router.tsx`.
3. Add a navigation entry (with the permission that gates it) to `NAV` in
   `apps/web/src/components/shell.tsx`.
4. If the backend changed, run `just gen-client` first.

## Add an endpoint or feature domain

1. Contract: request and response models in `packages/py/schemas/src/agentic_schemas/api.py`.
2. Data: model in `packages/py/db/src/agentic_db/models/` (inherit `TenantEntity`), export
   it in `models/__init__.py` and add the table to `TENANT_TABLES`; repository in
   `repositories/tenant.py`; attribute on `UnitOfWork` in `uow.py`.
3. Logic: a service module in `packages/py/services/src/agentic_services/`.
4. HTTP: a router in `apps/api/src/agentic_api/routers/`, included in `main.py`. Guard each
   route with `Depends(require_permission("..."))`; declare new permissions in
   `agentic_services/auth/permissions.py`.
5. `just migration name="..."`, `just gen-client`, tests.

## Add a migration

1. Change the models.
2. `just migration name="describe the change"` (autogenerates from the diff).
3. Read the generated file in `packages/py/db/src/agentic_db/migrations/versions/`; add
   data backfills by hand. Keep it backwards compatible with the previous release so
   rollbacks stay possible (add columns nullable first, drop in a later release).
4. `just migrate-check` proves upgrade, no drift, downgrade and upgrade again.

## Rename the project

Search and replace `agentic` (package prefix `agentic_`, npm scope `@agentic/`, chart name)
and set `APP_NAME`. Run `uv lock`, `pnpm install`, then the verify line.
