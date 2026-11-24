# Deployment

Three images, built from `infra/docker/`: `api`, `worker`, `web`. They are plain OCI
images configured only by environment variables, so the same artefacts run everywhere.
One release task (`python -m agentic_services.release`, in the `api` image) migrates the
database and bootstraps roles and agents; run it before starting new application pods.

External dependencies: PostgreSQL 16+ with the `vector` extension, and Redis 7+ or Valkey.

| Platform          | Postgres                      | Redis                 | How                                      |
| ----------------- | ----------------------------- | --------------------- | ---------------------------------------- |
| AWS EKS           | RDS / Aurora PostgreSQL       | ElastiCache           | Helm chart; IRSA for Bedrock             |
| AWS ECS (Fargate) | RDS                           | ElastiCache           | 3 services + 1 run-task, see below       |
| Azure AKS         | Azure Database for PostgreSQL | Azure Cache for Redis | Helm chart; workload identity            |
| Google GKE        | Cloud SQL                     | Memorystore           | Helm chart; workload identity            |
| Google Cloud Run  | Cloud SQL                     | Memorystore           | 3 services + 1 job, see below            |
| OpenShift         | Crunchy / EDB operator        | Redis operator        | Helm chart with `openshift.enabled=true` |
| Any server        | containers or managed         | containers or managed | `docker compose --profile full up`       |

Enable pgvector once per database (`CREATE EXTENSION vector`, allowed on all of the
managed services above); the first migration does it if the role has permission.

## Kubernetes (EKS, AKS, GKE, others)

```sh
kubectl create namespace agentic
kubectl -n agentic create secret generic agentic-secrets \
  --from-literal=DATABASE_URL='postgresql+asyncpg://user:pass@host:5432/db' \
  --from-literal=REDIS_URL='rediss://:pass@host:6379/0' \
  --from-literal=SECRET_KEY="$(openssl rand -base64 48)" \
  --from-literal=OIDC_CLIENT_SECRET='...'
helm upgrade --install agentic infra/helm/agentic -n agentic \
  --set image.registry=ghcr.io/your-org/your-repo/ --set image.tag=1.2.3 \
  --set ingress.host=agentic.example.com \
  --set config.PUBLIC_BASE_URL=https://agentic.example.com \
  --set config.OIDC_ISSUER=https://idp.example.com --set config.OIDC_CLIENT_ID=agentic
```

In production create the secret with External Secrets or the Secrets Store CSI driver
instead of `kubectl`. The chart ships: three Deployments, HPAs for API and worker,
readiness/liveness probes, PodDisruptionBudgets, NetworkPolicies, a pre install/upgrade
migration Job, non root read only containers, and an Ingress (all traffic goes to the web
pods, which proxy `/api`). SSE needs response buffering off and long read timeouts on the
ingress; the default annotations do that for ingress-nginx.

## OpenShift

Add `--set openshift.enabled=true`. The chart then omits fixed user ids (the restricted SCC
assigns them; images are group 0 writable where needed) and creates a `Route` instead of an
`Ingress`.

## AWS ECS

Create three ECS services from the three images plus a one off task for releases:

- `api`: port 8000, health check `GET /healthz`, behind an internal target group.
- `web`: port 8080, env `API_UPSTREAM=http://api.<namespace>:8000` (Service Connect or
  Cloud Map), behind the public ALB. Set the ALB idle timeout to 3600 s for SSE.
- `worker`: no port; health check command `python -m agentic_worker --check`.
- release: `aws ecs run-task` with the `api` image and command
  `python -m agentic_services.release` as a pipeline step before updating services.

Put secrets in Secrets Manager and reference them in the task definition `secrets` block.
Give the task role `bedrock:InvokeModel*` if you use Bedrock.

## Google Cloud Run

Deploy `api` and `web` as services (`web` with `API_UPSTREAM` set to the API URL, request
timeout 3600 s) and the release command as a Cloud Run job. Run the worker as a service
with CPU always allocated and minimum instances ≥ 1, because it polls Redis.

## Air gapped environments

Nothing in the running system calls the internet unless you configure it to.

1. **Images**: mirror the three images and the base images to your registry. Build with
   `--build-arg IMAGE_REGISTRY=registry.internal/mirror/`,
   `--build-arg UV_IMAGE=registry.internal/mirror/uv:0.13.9`,
   `--build-arg UV_INDEX_URL=https://pypi.internal/simple` and
   `--build-arg NPM_REGISTRY=https://npm.internal`. Deploy with
   `--set image.registry=registry.internal/agentic/`.
2. **Models**: serve a model inside the network with vLLM, Ollama or TGI and set
   `OPENAI_BASE_URL=http://llm.internal/v1`, `LLM_MODEL_DEFAULT=openai:<model>`,
   `LLM_MODEL_EMBEDDING=openai:<1024 dimension embedding model>`. Set
   `OPENAI_COMPAT_MODE=true` for older servers.
3. **Identity**: any internal OIDC provider (Keycloak, AD FS, Dex).
4. **Frontend**: system fonts, no CDN assets, strict `connect-src 'self'` CSP.
5. **Telemetry**: off by default; point `OTEL_EXPORTER_OTLP_ENDPOINT` at an internal collector.
6. **Tools**: `HTTP_TOOL_EGRESS_ALLOWLIST` is empty by default, so agents cannot make
   outbound requests.

The interactive API docs page (`/api/docs`, non production only) loads Swagger UI assets
from a CDN and will not render offline; `/api/openapi.json` still works.

## Terraform

`infra/terraform/` is a reference skeleton only (not applied or tested here). It shows the
inputs a real module needs; use your organisation's modules for networks, databases and
clusters.
