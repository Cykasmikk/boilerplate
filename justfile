# Single developer entry point. Run `just` to list recipes.
# Every recipe is one portable command per line so it behaves the same in
# sh (Linux, macOS, CI) and PowerShell (Windows).
set windows-shell := ["powershell.exe", "-NoLogo", "-NoProfile", "-Command"]

compose := "docker compose"

# No phone-home from build tooling (also required for air gapped builds).
export TURBO_TELEMETRY_DISABLED := "1"
export DO_NOT_TRACK := "1"

# List recipes
default:
    @just --list

# Install all dependencies, create .env, install git hooks
setup:
    uv sync --all-packages --locked
    pnpm install --frozen-lockfile
    uv run python scripts/ensure_env.py
    uv run python scripts/install_hooks.py

# Start Postgres + Redis in Docker, then API, worker and web with hot reload
dev:
    {{ compose }} up -d --wait postgres redis
    uv run python scripts/dev.py

# Python + frontend unit and integration tests (needs Docker for testcontainers)
test: test-py test-js

# Python tests with the coverage gate
test-py *args:
    uv run pytest --cov --cov-report=term --cov-report=xml {{ args }}

# Frontend unit and component tests
test-js:
    pnpm turbo run test

# Playwright end to end tests against the full compose stack
test-e2e:
    uv run python scripts/e2e.py

# Lint everything, including architecture boundaries
lint:
    uv run ruff check .
    uv run ruff format --check .
    uv run lint-imports
    pnpm turbo run lint
    pnpm prettier --check .

# Auto format and apply safe lint fixes
format:
    uv run ruff check --fix .
    uv run ruff format .
    pnpm prettier --write .

# Static type checks (mypy --strict, tsc --strict)
typecheck:
    uv run mypy
    pnpm turbo run typecheck

# Python import boundary contracts only
boundaries:
    uv run lint-imports

# Apply database migrations
migrate:
    uv run alembic -c packages/py/db/alembic.ini upgrade head

# Create a migration from model changes: just migration name="add widgets"
migration name:
    uv run python scripts/migration.py "{{ name }}"

# Upgrade, check for drift, downgrade to base, upgrade again
migrate-check:
    uv run alembic -c packages/py/db/alembic.ini upgrade head
    uv run alembic -c packages/py/db/alembic.ini check
    uv run alembic -c packages/py/db/alembic.ini downgrade base
    uv run alembic -c packages/py/db/alembic.ini upgrade head

# Load the demo tenant, users, roles and sample documents
seed:
    uv run python -m agentic_services.seed

# Regenerate openapi.json and the TypeScript client
gen-client:
    uv run python -m agentic_api.openapi packages/ts/api-client/openapi.json
    pnpm --filter @agentic/api-client run generate

# Fail if the generated client differs from what the backend produces
gen-client-check:
    uv run python scripts/check_client_drift.py

# Run agent evals. Uses FakeProvider unless LLM_MODEL_* is configured.
eval *args:
    uv run python -m agentic_agents.evals {{ args }}

# Build the frontend and all container images
build:
    pnpm turbo run build
    {{ compose }} --profile full build

# Start the full stack in containers
up:
    {{ compose }} --profile full up -d --build --wait

# Stop containers (keeps volumes)
down:
    {{ compose }} --profile full down

# Tail container logs
logs *services:
    {{ compose }} --profile full logs -f {{ services }}

# Remove build output, caches and local volumes
clean:
    {{ compose }} --profile full down --volumes --remove-orphans
    uv run python scripts/clean.py

# Dependency vulnerability audit
audit:
    uv run python scripts/audit.py

# Lint and render the Helm chart (uses a containerised helm if none is installed)
helm-check:
    uv run python scripts/helm_check.py
