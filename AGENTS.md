# Instructions for AI coding agents

Read this before changing anything. Humans: this doubles as the contributor cheat sheet.

## Commands

| Need                    | Command                                                            |
| ----------------------- | ------------------------------------------------------------------ |
| Install                 | `just setup`                                                       |
| Run locally             | `just dev`                                                         |
| Verify a change         | `just lint && just typecheck && just test`                         |
| API changed             | `just gen-client` (commit `openapi.json` and `src/generated`)      |
| Models changed          | `just migration name="..."`, review the file, `just migrate-check` |
| Agent behaviour changed | `just eval`                                                        |

Run the verify line before saying a task is done. Do not weaken a check to make it pass.

## Boundaries (enforced by `uv run lint-imports` and ESLint)

Python layers, top to bottom. A package may import only from layers below it:

```
agentic_api | agentic_worker | agentic_testing
agentic_services
agentic_agents
agentic_rag
agentic_runtime        (must not import agentic_db, agentic_jobs, sqlalchemy, arq)
agentic_db | agentic_jobs
agentic_schemas        (pydantic only)
agentic_core
```

- Only `agentic_api` may import FastAPI or Starlette.
- TypeScript: `@agentic/ui` must not import the API client or TanStack; nothing imports
  from `apps/`; import packages by entry point, never `@agentic/x/src/...`.

## Where things go

| Change                    | Location                                                                        |
| ------------------------- | ------------------------------------------------------------------------------- |
| New endpoint              | router in `apps/api/src/agentic_api/routers/`, logic in `packages/py/services/` |
| Request or response shape | `packages/py/schemas/src/agentic_schemas/api.py`                                |
| New table or column       | `packages/py/db/src/agentic_db/models/` + migration                             |
| New query                 | a repository in `packages/py/db/src/agentic_db/repositories/`                   |
| New agent or tool         | `packages/py/agents/src/agentic_agents/<agent>/` and `registry.py`              |
| New model provider        | `packages/py/runtime/src/agentic_runtime/llm/` and `registry.py`                |
| New setting               | `packages/py/core/src/agentic_core/settings.py` **and** `.env.example`          |
| New permission            | `packages/py/services/src/agentic_services/auth/permissions.py`                 |
| New screen                | `apps/web/src/features/`, route in `apps/web/src/router.tsx`                    |

## Conventions

- Python: `mypy --strict`, ruff, absolute imports, no `print`. Raise `AppError`
  subclasses from `agentic_core.errors`; never return error dicts.
- Never read `os.environ`; take `Settings`. Never hardcode a model id, URL or secret.
- All database access goes through a tenant scoped `UnitOfWork`. Do not write a query
  that bypasses `TenantRepository`. Side effects that must follow a commit (enqueue a
  job, publish an event) go in `uow.on_commit(...)`.
- Every mutating admin action calls `record_audit`.
- Agent loop state changes go through `RunStore.commit_*` only, one step per transaction.
  History is append only: never edit or delete persisted messages of a thread.
- Tools return errors as results (raise `ToolError`); side effecting tools set
  `requires_approval=True` and `idempotent=False`.
- TypeScript: strict, no `any` (lint error). Server state through TanStack Query and the
  generated client. Never hand write API types or fetch calls, except the SSE helper.
- UI must stay keyboard accessible and pass the axe checks in the e2e suite.
- Commits follow Conventional Commits (`feat:`, `fix:`, `docs:` ...); a hook checks it.

## Do not

- Edit `packages/ts/api-client/src/generated/**` or `openapi.json` by hand.
- Edit an applied migration; add a new one.
- Log secrets, tokens, or full prompt content at info level.
- Add a dependency without pinning it in `pyproject.toml` (`constraint-dependencies`) or
  the pnpm catalog in `pnpm-workspace.yaml`.

More detail: [docs/guides/extending.md](docs/guides/extending.md).
