# Agentic Monorepo

A production grade template for agentic AI applications: chat agents, tool using
agents, multi step workflows, RAG, human in the loop approvals and long running
background runs. Fork it, rename it, and add your agents and domains without
rebuilding auth, tenancy, persistence, streaming, observability or deployment.

- **Backend**: Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic
- **Frontend**: React 19, TypeScript (strict), Vite, TanStack Router and Query, Tailwind
- **Data**: PostgreSQL with pgvector, Redis (or Valkey)
- **Runs anywhere**: Docker Compose, Kubernetes (EKS, AKS, GKE, OpenShift) via Helm,
  ECS and Cloud Run with the same images, and air gapped networks
- **Any model**: Claude (API, Bedrock, Vertex, Foundry), OpenAI, Azure OpenAI, Bedrock,
  any OpenAI compatible server (vLLM, Ollama), or the built in FakeProvider
- **Any identity**: any OpenID Connect provider, API keys, or the built in dev issuer

## Prerequisites

| Tool                             | Version                     | Install                                           |
| -------------------------------- | --------------------------- | ------------------------------------------------- |
| Docker with Compose              | 24+                         | docker.com                                        |
| [uv](https://docs.astral.sh/uv/) | 0.13+                       | `winget install astral-sh.uv` / `brew install uv` |
| Node.js                          | 22.22+ (26 LTS recommended) | nodejs.org                                        |
| pnpm                             | 12                          | `npm install --global pnpm@12`                    |
| [just](https://just.systems)     | 1.40+                       | `winget install Casey.Just` / `brew install just` |

uv downloads the right Python for you. No cloud accounts or API keys are needed.

## Quickstart

```sh
git clone <your fork> && cd <repo>
just setup     # install dependencies, create .env, install git hooks
just dev       # Postgres + Redis in Docker; API, worker and web with hot reload
```

Open <http://localhost:5173> and sign in as `admin@example.com` /
`demo-admin-password`. Ask the Research Assistant "How many days of annual leave
do employees get?", approve the note it wants to save, and open the trace.

With no `LLM_MODEL_*` set the deterministic FakeProvider answers, so everything
works offline. To use a real model set two variables in `.env` and restart:

```sh
ANTHROPIC_API_KEY=sk-ant-...
LLM_MODEL_DEFAULT=anthropic:claude-opus-5-5
```

## Project map

```
apps/
  api/        FastAPI service: HTTP only (routers, middleware, error model)
  worker/     arq worker: agent runs, document ingestion, stale run reaper
  web/        React single page app
packages/
  py/
    core/       settings, logging, telemetry, errors, security primitives, key value store
    schemas/    Pydantic API contracts and typed run events (source of truth)
    db/         SQLAlchemy models, repositories, unit of work, Alembic migrations
    jobs/       job queue interface + arq implementation
    runtime/    the agent runtime: providers, tools, loop, memory, guardrails, MCP, evals
    rag/        parsing, chunking, embeddings, hybrid retrieval, ingestion
    agents/     agent definitions, their tools, prompts and eval datasets
    services/   application services shared by API and worker (auth, runs, documents...)
    testing/    pytest fixtures and an in memory agent test harness
  ts/
    api-client/ TypeScript client generated from OpenAPI (never hand written)
    ui/         shared presentational components
    config/     shared tsconfig and ESLint config (incl. boundary rules)
infra/        Dockerfiles, Helm chart, Terraform reference
scripts/      cross platform helpers behind the just recipes
docs/         architecture, guides, reference, ADRs
```

Dependencies only point downwards (apps → services → agents → rag → runtime →
db/jobs → schemas → core) and CI fails on violations. See
[docs/architecture.md](docs/architecture.md).

## Common tasks

| Task                                             | Command                                              |
| ------------------------------------------------ | ---------------------------------------------------- |
| Run everything locally with hot reload           | `just dev`                                           |
| Unit and integration tests                       | `just test`                                          |
| End to end tests (Playwright against containers) | `just test-e2e`                                      |
| Lint, format check, architecture boundaries      | `just lint`                                          |
| Auto format                                      | `just format`                                        |
| Type check (mypy strict, tsc strict)             | `just typecheck`                                     |
| Apply migrations / create one                    | `just migrate` / `just migration name="add widgets"` |
| Load demo data                                   | `just seed`                                          |
| Regenerate the API client after changing the API | `just gen-client`                                    |
| Run agent evals                                  | `just eval`                                          |
| Full stack in containers                         | `just up` / `just down`                              |
| Lint and render the Helm chart                   | `just helm-check`                                    |
| Remove build output and volumes                  | `just clean`                                         |

## Documentation

- [Architecture](docs/architecture.md): diagrams, data model, repository structure
- [Extending](docs/guides/extending.md): add an agent, tool, provider, MCP server, screen, migration
- [Deployment](docs/guides/deployment.md): Kubernetes, OpenShift, ECS, Cloud Run, air gapped
- [Runbook](docs/guides/runbook.md): deploy, rollback, rotate keys, debug a stuck run
- [Security checklist](docs/reference/security.md): OWASP ASVS L2 and LLM Top 10 mapping
- [Versions and assumptions](docs/reference/versions.md) · [Build log](docs/reference/build-log.md)
- [Architecture decision records](docs/adr/README.md)
- [AGENTS.md](AGENTS.md): conventions for AI coding agents working in this repo
