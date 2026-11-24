# Architecture decision records

Short records of the non obvious choices. Add a new numbered section for each new decision.

## 0001 Repository structure: apps + layered packages

**Decision.** `apps/{api,worker,web}` are thin deployables; `packages/py/*` and
`packages/ts/*` hold shared code in strict layers (core → schemas → db/jobs → runtime →
rag → agents → services → apps).
**Why.** Each deployable needs the same building blocks; layers give every piece one
reason to change and let the runtime be tested without infrastructure. Growth is by
adding a folder (agent, domain, app), not by moving code.
**Alternatives.** One package per bounded context (more ceremony for a template); a single
backend package (boundaries erode).

## 0002 Boundaries enforced by tools

**Decision.** import-linter contracts for Python; ESLint `no-restricted-imports` plus pnpm
strict dependencies for TypeScript. Both run in `just lint` and CI.
**Why.** Conventions that are not checked decay. `no-restricted-imports` is built into
ESLint, so no plugin has to keep up with ESLint majors.

## 0003 Tooling choices

uv workspaces with one `constraint-dependencies` list (single place to pin Python);
pnpm catalog for JavaScript; `mypy --strict`; ESLint flat config + Prettier;
`@hey-api/openapi-ts` for the client; commitizen for conventional commits and the
changelog; `just` recipes kept to one portable command per line so they behave the same in
sh and PowerShell.

## 0004 Authentication: backend for frontend with server side sessions

**Decision.** The API runs the OIDC code flow (PKCE) and gives the browser an opaque
`HttpOnly` session cookie plus a CSRF token. API clients use bearer JWTs or API keys.
**Why.** Tokens in browser storage are exposed to XSS; this keeps them server side and
works with any OIDC provider. A built in dev issuer gives zero setup local runs and is
refused in production.

## 0005 Background jobs: arq behind `JobQueue`

**Decision.** arq on Redis, used only through the two method `JobQueue` protocol.
**Why.** Small, async native, Redis is already required. Jobs carry identifiers only and
state lives in Postgres, so swapping in Celery or Temporal means one new class.
**Consequence.** arq pins `redis<6` (see versions.md).

## 0006 Agent runtime: minimal, framework agnostic, resumable

**Decision.** A small loop that derives its next action from persisted history and commits
one step per transaction, behind `RunStore` / `EventSink` protocols. Other frameworks plug
in through `AgentEngine`; no adapter ships.
**Why.** Resumability, auditability and approvals are properties of persistence, which
general frameworks leave to the application. A minimal loop makes those guarantees easy
to test.
**Providers.** Claude uses the official Anthropic SDK (required to replay thinking blocks
faithfully and to reach Bedrock, Vertex and Foundry). OpenAI and Azure use the Chat
Completions wire protocol over httpx, because that protocol is implemented by most self
hosted servers, which is what makes air gapped deployments work. Bedrock uses boto3
Converse for non Claude models.
**Consequences.** History is append only and a run's memory window is frozen when it
starts, so providers that bind reasoning state to the conversation prefix, and prompt
caches, stay valid. Provider state is replayed only inside the run that produced it.

## 0007 Run events on Redis Streams

**Decision.** Each run writes typed events to a capped, expiring Redis stream; SSE reads it.
**Why.** The requirement is live fan out across processes _and_ resume with
`Last-Event-ID`. Plain pub/sub cannot replay; a stream does both with one primitive.
**Embeddings.** Vector column fixed at 1024 dimensions with an HNSW cosine index: the size
most embedding models offer natively or by truncation. Changing it is a migration.
**Retrieval.** Vector and full text rankings fused with reciprocal rank fusion in one SQL
statement; no score normalisation to tune.

## 0008 Tenant isolation in the repository layer; RLS optional

**Decision.** `TenantRepository` filters every read and stamps every write; request code
only ever gets a tenant scoped `UnitOfWork`. Postgres row level security is an opt in
second layer: `DATABASE_RLS_ENABLED` makes each transaction announce its tenant, and
policies must be added by the operator.
**Why.** Repository enforcement works with any Postgres role and is proven by tests. RLS
needs a non superuser application role and careful policy management, so it is not forced
on every adopter.
**Status.** The session hook exists; shipping and testing the policies is open work.

## 0009 Structured output shown as streamed text

**Decision.** Agents with an output model declare one text field. The runtime streams only
that field's characters to the UI, stores it as the assistant message, and stores the
validated object on the run.
**Why.** Users see prose appear token by token rather than raw JSON, later turns get clean
history, and consumers still get a validated object.

## 0010 Deployment shape

**Decision.** Three images configured by environment only; nginx in the web image proxies
`/api`; a release task migrates and bootstraps; Helm for Kubernetes and OpenShift; the same
images for ECS and Cloud Run; image registry and package indexes are build arguments.
**Why.** One artefact set for every platform and for air gapped networks, with no
platform specific code paths.
