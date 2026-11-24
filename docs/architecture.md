# Architecture

## System context

```mermaid
flowchart LR
  user([User: browser or phone]) -->|HTTPS| web[Web: nginx + React SPA]
  client([API client]) -->|Bearer JWT or API key| api
  web -->|/api same origin| api[API: FastAPI]
  api --> pg[(PostgreSQL + pgvector)]
  api --> redis[(Redis)]
  worker[Worker: arq] --> pg
  worker --> redis
  api -. enqueue .-> redis -. jobs .-> worker
  api & worker -->|LLM calls| llm[[Model providers]]
  api & worker -->|tools| mcp[[MCP servers and allowlisted HTTP]]
  api -->|OIDC| idp[[Identity provider]]
  api & worker -->|OTLP| otel[[Tracing backend]]
```

Three deployables (API, worker, web) share libraries, not code copies. Postgres is the
system of record; Redis carries sessions, rate limits, locks, the job queue and run event
streams, all of which can be lost without losing data.

## Request flow

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as API
  participant P as Postgres
  B->>A: request (session cookie + X-CSRF-Token, or bearer / API key)
  A->>A: request id, body size limit, security headers
  A->>A: authenticate → Principal (tenant, permissions), CSRF, rate limits
  A->>A: require_permission("resource:action")
  A->>P: UnitOfWork scoped to the tenant (one transaction)
  A->>A: service logic, audit record
  A->>P: commit, then run on_commit callbacks (enqueue, publish)
  A-->>B: JSON, or RFC 9457 problem details on error
```

## Agent run lifecycle

```mermaid
stateDiagram-v2
  [*] --> queued: POST /threads/{id}/runs
  queued --> running: executor takes the lock
  running --> running: model step / tools step (one transaction each)
  running --> awaiting_approval: a tool needs approval
  awaiting_approval --> queued: all approvals decided
  running --> completed: final answer (validated if structured)
  running --> failed: provider error, budget, guardrail, invalid output
  running --> cancelled: cancel requested
  queued --> cancelled
  awaiting_approval --> cancelled
  running --> queued: executor died, reaper re-enqueues (resume)
  completed --> [*]
  failed --> [*]
  cancelled --> [*]
```

The loop (`agentic_runtime.loop.AgentRunner`) keeps no state between steps. Each pass
loads a snapshot, makes one decision from persisted history and commits one step, so a
crash can only happen between steps and resuming is "run the loop again". Tools marked
`idempotent=False` are not repeated if the process died while they were in flight.

## Streaming flow

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as API
  participant R as Redis stream run:{id}:events
  participant X as Executor (API task or worker)
  B->>A: POST /threads/{id}/runs → 202 run
  A-->>X: dispatch (inline task, or arq job)
  B->>A: GET /runs/{id}/events (SSE)
  X->>R: XADD typed events (run.started, message.delta, tool_call.*, ...)
  A->>R: XREAD from Last-Event-ID
  A-->>B: id / event / data frames
  Note over B,A: on disconnect the browser reconnects with Last-Event-ID and resumes
  X->>R: run.completed
  A-->>B: run.completed, stream closes
```

Event models live in `agentic_schemas.events` and are exported in OpenAPI as the `RunEvent`
union, so the frontend gets a discriminated TypeScript type.

## Data model

```mermaid
erDiagram
  tenants ||--o{ users : has
  tenants ||--o{ roles : has
  roles }o--o{ permissions : grants
  users }o--o{ roles : assigned
  tenants ||--o{ api_keys : has
  tenants ||--o{ audit_logs : records
  tenants ||--o{ agents : has
  agents ||--o{ threads : hosts
  users ||--o{ threads : owns
  threads ||--o{ messages : contains
  threads ||--o{ runs : has
  runs ||--o{ run_steps : has
  runs ||--o{ tool_calls : makes
  runs ||--o{ approvals : needs
  runs ||--o{ usage_events : costs
  tenants ||--o{ prompt_versions : overrides
  tenants ||--o{ documents : owns
  documents ||--o{ chunks : split_into
  chunks ||--o{ embeddings : embedded_as
```

Every tenant owned table has `tenant_id`; primary keys are UUIDv7 (time ordered).

## Repository structure and why

- **`apps/` are thin and independently deployable.** The API contains HTTP concerns
  only, the worker contains job wiring only. Both call `agentic_services`, which is why
  a run behaves identically inline or queued.
- **`packages/py/*` are layered libraries**, each with one reason to change. The agent
  runtime knows nothing about SQL, queues or HTTP frameworks: it talks to `RunStore`,
  `EventSink`, `Retriever` and `LLMProvider` protocols. That keeps it unit testable in
  memory (the whole loop suite runs without Docker) and lets teams replace the loop with
  another framework through `agentic_runtime.engines`.
- **It scales by addition, not reorganisation.** A new agent is a folder in
  `agentic_agents`; a new domain is a model file, a repository, a service module and a
  router; a new deployable is a folder in `apps/` that composes the same libraries.
- **Contracts flow one way.** Pydantic models → OpenAPI → generated TypeScript client.
- **Boundaries are executable.** import-linter contracts (in `pyproject.toml`) and
  ESLint restricted imports fail CI on a violation.

Decisions and trade offs are recorded in [adr/README.md](adr/README.md).
