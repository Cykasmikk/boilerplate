# Security checklist

Where each control lives. "Partial" and "Not done" items are stated as such.

## OWASP ASVS 4.0 Level 2

| Area                  | Control                                                                                                                                                                    | Where                                                                                                                            |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| V1 Architecture       | Layered design with enforced boundaries; trust boundary at the API                                                                                                         | `pyproject.toml` (import-linter), `docs/architecture.md`                                                                         |
| V2 Authentication     | OIDC (code flow + PKCE, state, nonce); Argon2id for dev passwords; generic login errors; login rate limit                                                                  | `agentic_services/auth/{oidc,service,tokens}.py`, `agentic_core/security.py`                                                     |
| V2 Service auth       | API keys: 256 bit random, stored as HMAC-SHA256, shown once, expiry, revocation                                                                                            | `agentic_services/admin.py`, `auth/service.py`                                                                                   |
| V3 Sessions           | Opaque server side sessions; `HttpOnly`, `SameSite=Lax`, `Secure` + `__Host-` prefix over HTTPS; idle and absolute timeout; logout invalidates                             | `auth/sessions.py`, `agentic_api/routers/auth.py`, `deps.py`                                                                     |
| V4 Access control     | Deny by default; `require_permission` on every route; tenant isolation in repositories; no privilege escalation through role or key management; 404 for other tenants' ids | `agentic_api/deps.py`, `agentic_db/repositories/base.py`, `agentic_services/admin.py`; tests in `apps/api/tests/test_tenancy.py` |
| V5 Validation         | Pydantic validation on every input; parameterised SQL only; sandboxed prompt templates                                                                                     | `agentic_schemas/api.py`, `agentic_runtime/prompts.py`                                                                           |
| V7 Errors and logging | RFC 9457 errors, no stack traces to clients; structured logs with correlation ids; audit log for admin and approval actions                                                | `agentic_api/errors.py`, `middleware.py`, `agentic_services/audit.py`                                                            |
| V8 Data protection    | `Cache-Control: no-store` on API responses; secrets as `SecretStr`; statements traced without parameter values                                                             | `middleware.py`, `settings.py`, `agentic_db/tracing.py`                                                                          |
| V9 Communications     | TLS terminated at the ingress; HSTS when `PUBLIC_BASE_URL` is https; production refuses http                                                                               | `middleware.py`, `settings.py`                                                                                                   |
| V10 Malicious code    | Lockfiles, pinned versions, dependency audit, SAST, container scan, SBOM                                                                                                   | `uv.lock`, `pnpm-lock.yaml`, `.github/workflows/security.yml`                                                                    |
| V11 Business logic    | Idempotency keys; one active run per thread; run budgets; rate limits per user, tenant and run creation                                                                    | `agentic_services/runs/service.py`, `ratelimit.py`, `agentic_runtime/loop.py`                                                    |
| V12 Files             | Type decided from content (magic bytes), size limits enforced while streaming, filename sanitised, stored in the database not on a web root                                | `agentic_rag/parsing.py`, `agentic_services/documents.py`, `middleware.py`                                                       |
| V13 API               | CSRF token for cookie sessions; CORS allowlist (off by default, same origin); JWT algorithm pinning (no `none`, no HMAC); trusted hosts                                    | `deps.py`, `main.py`, `auth/tokens.py`                                                                                           |
| V14 Configuration     | Secure headers (CSP, HSTS, X-Frame-Options, Referrer-Policy, nosniff); non root read only containers, dropped capabilities; fail fast on unsafe production config          | `middleware.py`, `infra/docker/nginx.conf.template`, `infra/helm`, `settings.py`                                                 |

Not done here (deployment responsibility): encryption at rest (use the managed database
and disk encryption of your platform), WAF, MFA (enforce at the identity provider), log
retention, backup and restore drills.

## OWASP Top 10 for LLM Applications (2025)

| Risk                                   | Mitigation                                                                                                                                                                                            | Where                                                     |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| LLM01 Prompt injection                 | Tool output and retrieved text are treated as untrusted: heuristics flag or block instruction like content; the system prompt says so; side effecting tools need human approval; per tool permissions | `agentic_runtime/guardrails.py`, `loop.py`, agent prompts |
| LLM02 Sensitive information disclosure | PII redaction hook on input and tool output; tenant scoped retrieval; prompt content not logged or traced unless `OTEL_CAPTURE_CONTENT`                                                               | `guardrails.py`, `agentic_rag/retrieval.py`               |
| LLM03 Supply chain                     | Pinned dependencies, audits, SBOM, signed provenance on release images                                                                                                                                | `security.yml`, `release.yml`                             |
| LLM04 Data and model poisoning         | Uploads need `documents:write`, are audited and attributable; notes saved by agents need approval                                                                                                     | `documents.py`, `research_assistant/agent.py`             |
| LLM05 Improper output handling         | Structured output validated against Pydantic; Markdown rendered without raw HTML; strict CSP                                                                                                          | `llm/schema.py`, `apps/web/.../run-view.tsx`, nginx CSP   |
| LLM06 Excessive agency                 | Per agent tool allowlist; `requires_approval`; tools run with the caller's frozen permissions; approver needs the tool's permission; MCP tools need approval by default                               | `tools/base.py`, `loop.py`, `runs/service.py`, `mcp.py`   |
| LLM07 System prompt leakage            | No secrets in prompts; prompts versioned and auditable                                                                                                                                                | `prompts.py`                                              |
| LLM08 Vector and embedding weaknesses  | Every vector query filters by tenant; embeddings deleted with their document                                                                                                                          | `agentic_rag/retrieval.py`, `documents.py`                |
| LLM09 Misinformation                   | Citations required by the reference agent; eval harness with scorers                                                                                                                                  | `research_assistant/`, `agentic_runtime/evals.py`         |
| LLM10 Unbounded consumption            | Max steps, tokens and cost per run; request and upload size limits; rate limits; tool timeouts; output size cap on tool results                                                                       | `loop.py`, `settings.py`, `guardrails.py`                 |

## Tool sandboxing guidance

Tools run in the API or worker process with that process's network and credentials.

- Keep `HTTP_TOOL_EGRESS_ALLOWLIST` minimal. It is checked on every redirect hop and
  refuses private addresses for wildcard entries, but DNS rebinding between check and
  connect is possible: enforce egress at the network too (NetworkPolicy, security groups,
  an egress proxy).
- Do not give agents tools that execute model written code in process. Run such code in an
  isolated sandbox (gVisor/Firecracker job, a separate locked down service) and expose it
  as an MCP server or HTTP tool with approval.
- Give tools the narrowest credentials possible (a read only database role, a scoped API
  token) through `ToolContext.services`, never through global state.
- Mark anything with side effects `requires_approval=True` and `idempotent=False`.

## Known gaps

- Row level security is prepared (`DATABASE_RLS_ENABLED` sets `app.tenant_id` per
  transaction) but the policies are not shipped; isolation relies on the repository layer.
- Prompt injection defences are heuristic by nature.
- No built in malware scanning of uploads; add a scanner in `DocumentService.upload`.
