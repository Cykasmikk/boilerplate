# Runbook

## Deploy

1. Tag a release: `uv run cz bump` (updates `CHANGELOG.md`, creates `vX.Y.Z`), push the tag.
   The Release workflow builds and pushes images tagged with the version and the git SHA.
2. `helm upgrade --install agentic infra/helm/agentic -n agentic --set image.tag=X.Y.Z ...`
3. The pre upgrade hook runs migrations and bootstrap. If it fails, the upgrade stops and
   the old pods keep serving. Read the Job logs: `kubectl -n agentic logs job/agentic-release-<rev>`.
4. Verify: `GET /readyz` returns `ok` for database, redis and migrations.

## Roll back

1. `helm rollback agentic <revision> -n agentic` returns to the previous images.
2. Migrations are written to be backwards compatible with the previous release, so a
   rollback normally needs no schema change. If a migration must be reverted:
   `alembic -c packages/py/db/alembic.ini downgrade -1` from a pod of the _newer_ image.
3. Runs that were executing are picked up by the workers of the rolled back version and
   resume from their last committed step.

## Run migrations manually

`python -m agentic_services.release` (migrate + bootstrap) or
`alembic -c packages/py/db/alembic.ini upgrade head` in the `api` image. Check the current
revision with `alembic ... current`; `/readyz` reports `migrations: failed` when behind.

## Rotate keys and secrets

| Secret                    | Procedure                                                      | Effect                                                                       |
| ------------------------- | -------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| `SECRET_KEY`              | change in the secret store, restart API and worker             | all browser sessions end and **all API keys stop working**; reissue API keys |
| Database / Redis password | rotate in the provider, update the secret, rolling restart     | none                                                                         |
| LLM provider key          | update the secret, rolling restart                             | none; add a fallback model first for zero downtime                           |
| `OIDC_CLIENT_SECRET`      | add the new secret at the IdP, update, restart, remove the old | none                                                                         |
| IdP signing keys          | nothing: JWKS is refetched when an unknown key id appears      | none                                                                         |
| A user's API key          | Admin → API keys → Revoke, then create a new one               | immediate                                                                    |
| Dev issuer key            | set `AUTH_DEV_PRIVATE_KEY` or restart (dev only)               | dev tokens end                                                               |

## Debug a stuck run

1. Find it: `GET /api/v1/runs/{id}` and `GET /api/v1/runs/{id}/trace` (or the Trace screen).
2. Read the status:
   - `awaiting_approval`: waiting for a person. Check the Approvals screen.
   - `queued` for more than a minute: no worker took it. Check worker pods and Redis;
     the reaper re-enqueues queued and stale runs every 20 seconds.
   - `running` with an old `heartbeat_at`: the executor died. The reaper re-enqueues it
     after `RUN_STALE_AFTER_SECONDS`; it resumes from the last step in the trace.
   - `failed`: `error_code` says why (`provider_error`, `budget_exceeded`,
     `max_steps_exceeded`, `invalid_output`, `guardrail_violation`, `model_refusal`).
3. Follow one run in the logs: every line carries `run_id`, `tenant_id` and `request_id`.
   In traces, search for the `invoke_agent` span with attribute `agentic.run.id`.
4. Force a retry: delete the lock (`DEL run:<id>:lock` in Redis); the reaper picks the run
   up. To stop it instead: `POST /api/v1/runs/{id}/cancel`.

## Scale workers

- Agent runs are I/O bound. Each worker runs 10 jobs concurrently (`max_jobs` in
  `apps/worker/src/agentic_worker/main.py`).
- Scale out: `--set worker.autoscaling.maxReplicas=N` or `kubectl scale`. Any worker can
  take any job; state is in Postgres.
- Watch: Redis queue length (`arq:queue`), run latency, database connections
  (`DATABASE_POOL_SIZE` × replicas must stay under Postgres `max_connections`; use
  PgBouncer beyond that), and provider rate limits (add fallback models).
- Scale in is safe: interrupted jobs are retried by arq and resume.

## Common alerts

| Symptom                                | Likely cause                                     | Action                                          |
| -------------------------------------- | ------------------------------------------------ | ----------------------------------------------- |
| `/readyz` 503, `migrations: failed`    | release job did not run                          | run the release task                            |
| many `429`                             | rate limits too low for the workload             | raise `RATE_LIMIT_*`                            |
| runs fail with `provider_error`        | provider outage or bad key                       | check provider status, add a fallback chain     |
| documents stay `pending`               | no worker, or the embedding model is unreachable | check worker logs                               |
| embeddings fail with a dimension error | model output size ≠ 1024                         | see "Change the embedding size" in extending.md |
