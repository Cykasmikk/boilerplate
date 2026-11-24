# Versions and assumptions

Versions were looked up on **2026-11-24** from PyPI, the npm registry, Docker Hub and
nodejs.org, not from memory. Python pins live in `pyproject.toml`
(`constraint-dependencies`), JavaScript pins in the catalog of `pnpm-workspace.yaml`;
both lockfiles are committed.

## Runtime and tooling

| Component                    | Version                           | Note                           |
| ---------------------------- | --------------------------------- | ------------------------------ |
| Python                       | 3.13 (3.13.18 in images)          | baseline required 3.13+        |
| Node.js                      | 26 LTS in CI and images           | verified locally on 22.22      |
| PostgreSQL + pgvector        | 18 + 0.8.7                        | `pgvector/pgvector:0.8.7-pg18` |
| Redis                        | 8.12                              | Valkey works too               |
| nginx (unprivileged)         | 1.30.6                            | web image                      |
| uv / pnpm / just / Turborepo | 0.13.9 / 12.23.0 / 1.59 / 2.11.13 |                                |

## Python

fastapi 0.165.0 · starlette 1.10.0 · uvicorn 0.54.0 · pydantic 2.14.4 ·
pydantic-settings 2.16.3 · sqlalchemy 2.1.9 · alembic 1.20.1 · asyncpg 0.32.0 ·
pgvector 0.5.1 · arq 0.28.0 · redis 5.3.1 · structlog 26.1.0 · opentelemetry 1.45.2
(instrumentations 0.66b2) · httpx 0.28.1 · pyjwt 2.15.1 · cryptography 50.0.2 ·
argon2-cffi 25.1.0 · anthropic 2.13.0 · boto3 1.44.10 · mcp 2.3.0 · pypdf 7.1.1 ·
python-docx 1.2.0 · beautifulsoup4 4.15.0 · jinja2 3.1.6 · pytest 9.2.0 ·
pytest-asyncio 1.5.0 · testcontainers 4.15.0 · ruff 0.17.6 · mypy 2.4.1 ·
import-linter 2.17 · commitizen 4.20.0

## JavaScript

react 19.3.1 · typescript 6.0.3 · vite 8.3.8 · @tanstack/react-router 1.170.46 ·
@tanstack/react-query 5.108.4 · tailwindcss 4.3.5 · @hey-api/openapi-ts 0.99.0 ·
eslint 10.15.0 · typescript-eslint 8.74.0 · prettier 3.10.1 · vitest 5.1.1 ·
@playwright/test 1.65.1 · @axe-core/playwright 4.14.0

## Deliberately not the newest

| Package                                  | Pinned   | Latest | Why                                                                           |
| ---------------------------------------- | -------- | ------ | ----------------------------------------------------------------------------- |
| typescript                               | 6.0.3    | 7.0.2  | typescript-eslint 8.74 supports `<6.1.0`                                      |
| redis (Python)                           | 5.3.1    | 8.2.0  | arq 0.28 requires `redis<6`                                                   |
| eslint-plugin-jsx-a11y                   | not used | 6.10.2 | no ESLint 10 support; accessibility is checked with axe in Playwright instead |
| opentelemetry-instrumentation-sqlalchemy | not used | 0.66b2 | does not support SQLAlchemy 2.1; replaced by `agentic_db/tracing.py`          |

pnpm 12 applies a release age cooldown; a few pinned packages were newer than it, so
pnpm recorded them under `minimumReleaseAgeExclude` in `pnpm-workspace.yaml`. Remove
those entries (and re-pin one release back) if you prefer the cooldown over "latest".

## Assumptions

1. Web and API are served from one origin (nginx or the ingress proxies `/api`), so
   cookies are first party and CORS is off by default.
2. Postgres and Redis are provided by the platform in production; the chart does not
   install them.
3. Uploaded files are stored in Postgres (`documents.content`), limited to 20 MB. Move to
   object storage if you need larger files (implement in `DocumentService`).
4. Embeddings are 1024 dimensional (ADR 0007).
5. One active run per thread; a thread belongs to the user who created it; approvals are
   visible tenant wide to anyone with `approvals:read`.
6. Tool calls are at least once for idempotent tools and at most once for others after a
   crash.
7. Model ids are never in code. Prices come from `LLM_PRICING`; without it real models
   report a cost of 0.
8. Token counts for non Claude providers are estimated (about four characters per token)
   when the provider does not return usage.
9. Tenants are created by the release bootstrap (`AUTH_DEFAULT_TENANT`) or an operator,
   never implicitly from a token claim.
10. The demo users and passwords exist only when `ENVIRONMENT=dev` and `AUTH_MODE=dev`.
11. Claude models are called without sampling parameters and without a `thinking`
    parameter (model defaults apply); set depth with `ANTHROPIC_EFFORT`.
12. The developer machine has Docker; tests use testcontainers.
