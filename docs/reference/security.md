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

## OWASP Top 10 for LLM Applications (2026)

| Risk                                   | Mitigation                                                                                                                                                                                                                                                                    | Where                                                                             |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| LLM01 Prompt injection                 | Tool output and retrieved text are untrusted: invisible Unicode (zero width, bidi, tag block) is stripped at every stage; heuristics run on NFKC normalised text and flag or block; the system prompt says so; side effecting tools need human approval; per tool permissions | `agentic_core/text.py`, `agentic_runtime/guardrails.py`, `loop.py`, agent prompts |
| LLM02 Sensitive information disclosure | PII redaction on input and tool output; tenant scoped retrieval; prompt content not logged or traced unless `OTEL_CAPTURE_CONTENT`                                                                                                                                            | `guardrails.py`, `agentic_rag/retrieval.py`                                       |
| LLM03 Excessive agency                 | Per agent tool allowlist; `requires_approval`; tools run with the caller's frozen permissions; approver needs the tool's permission; MCP tools need approval by default                                                                                                       | `tools/base.py`, `loop.py`, `runs/service.py`, `mcp.py`                           |
| LLM04 Supply chain                     | Pinned dependencies and actions (commit SHA), audits, SBOM, signed provenance; MCP servers restricted to reviewed tools (`tools`) with pinned definitions (`tools_sha256`)                                                                                                    | `security.yml`, `release.yml`, `mcp.py`                                           |
| LLM05 Data and model poisoning         | Uploads need `documents:write`, are audited and attributable; content normalised before embedding; notes saved by agents need approval                                                                                                                                        | `documents.py`, `agentic_rag/parsing.py`, `research_assistant/agent.py`           |
| LLM06 Unbounded consumption            | Max steps, tokens and cost per run; production refuses to start unless every configured model has a price (otherwise the cost cap is inert); prices match dated snapshot ids; request and upload size limits; rate limits; tool timeouts; tool output cap                     | `loop.py`, `settings.py`, `guardrails.py`                                         |
| LLM07 Misinformation                   | Citations required by the reference agent; eval harness with scorers and an LLM judge that grades against the retrieved sources                                                                                                                                               | `research_assistant/`, `agentic_runtime/evals.py`                                 |
| LLM08 Hidden context exposure          | No secrets in system prompts; authorisation enforced in code, never by the model; prompts versioned and auditable                                                                                                                                                             | `prompts.py`, `deps.py`                                                           |
| LLM09 Vector and embedding weaknesses  | Every vector query filters by tenant; content normalised before embedding; embeddings deleted with their document                                                                                                                                                             | `agentic_rag/`, `documents.py`                                                    |
| LLM10 Improper output handling         | Structured output validated against Pydantic; Markdown rendered without raw HTML; images from model output shown as links, never loaded; links `noopener noreferrer nofollow`; strict CSP                                                                                     | `llm/schema.py`, `apps/web/.../run-view.tsx`, nginx CSP                           |

## OWASP Top 10 for Agentic Applications (2026)

| Risk                                     | Mitigation                                                                                                                                                                              | Where                                                      |
| ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| ASI01 Agent goal hijack                  | LLM01 controls; agent instructions fixed per version and recorded on every run                                                                                                          | `guardrails.py`, `prompts.py`                              |
| ASI02 Tool misuse and exploitation       | Tool allowlist per agent; argument validation against each tool's schema; approval for side effects; egress allowlist checked on every redirect                                         | `tools/base.py`, `tools/builtin.py`, `agentic_core/net.py` |
| ASI03 Identity and privilege abuse       | Runs carry the requesting user's frozen permissions; no privilege escalation through roles or keys; approver must hold the tool's permission                                            | `runs/service.py`, `admin.py`                              |
| ASI04 Agentic supply chain               | MCP tool allowlist, definition pinning, description scanning; SHA pinned actions; SBOM                                                                                                  | `mcp.py`, workflows                                        |
| ASI05 Unexpected code execution          | No tool executes model written code; sandboxed prompt templates (Jinja `SandboxedEnvironment`)                                                                                          | `prompts.py`, guidance below                               |
| ASI06 Memory and context poisoning       | Conversation summary fenced as untrusted data, never instructions; invisible characters stripped; memory scoped to one thread                                                           | `memory.py`                                                |
| ASI07 Insecure inter-agent communication | No agent to agent channel ships. If you add one, pass outputs through the guardrail pipeline as `tool_output`                                                                           | `guardrails.py`                                            |
| ASI08 Cascading failures                 | Step, token and cost budgets; one active run per thread; provider retries with fallback chains; crash safe resume without repeating non idempotent tools                                | `loop.py`, `llm/route.py`, worker reaper                   |
| ASI09 Human-agent trust exploitation     | Approval cards show the exact tool and arguments; every decision audited with the approver                                                                                              | `run-view.tsx`, `runs/service.py`, `audit.py`              |
| ASI10 Rogue agents                       | Each tenant's agent row has an `is_active` switch checked before every run (set it in the database; no API yet); any run can be cancelled; every step, tool call and approval is traced | `runs/service.py`, `/runs/{id}/cancel`, `/runs/{id}/trace` |

## OWASP Secure Coding with AI (repository controls)

| Section                                                    | Control                                                                                                                          | Where                                                  |
| ---------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| 1-2 Hallucinated and outdated dependencies                 | Lockfiles; pnpm `minimumReleaseAge`; `pip-audit` and `pnpm audit` in CI                                                          | `pnpm-workspace.yaml`, `ci.yml`                        |
| 3, 11 Prompt injection in the dev loop, CI confused deputy | No workflow runs on `pull_request_target` or comments; job scoped `permissions`                                                  | `.github/workflows/`                                   |
| 6-7 Rules files, out of scope edits                        | `CODEOWNERS` covers `AGENTS.md`, `CLAUDE.md`, `.claude/`, CI, infra, lockfiles and security code. Enforce with branch protection | `.github/CODEOWNERS`                                   |
| 9 Context leakage                                          | Secrets excluded from AI assistant context                                                                                       | `.claude/settings.json`, `.cursorignore`, `.aiexclude` |
| 10 Prompt to code supply chain                             | Third party actions pinned to commit SHAs; Dependabot                                                                            | workflows, `dependabot.yml`                            |
| 12 Markdown, link and Unicode injection                    | Pre-commit and CI fail on invisible or bidi characters; chat never loads model supplied images                                   | `scripts/check_unicode.py`, `run-view.tsx`             |
| 8, 14 Tests and accountability                             | Conventional commits; human review via CODEOWNERS; tests for every security control                                              | `ci.yml`, `CODEOWNERS`                                 |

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
- PII is not redacted from the model's own answers (the `output` stage) by default; enable
  it with `PiiRedactor(stages=("input", "tool_output", "output"))` if answers may echo
  personal data from elsewhere.
- Any user with `approvals:decide` can decide any pending approval in the tenant (one
  shared inbox). Restrict the permission to reviewers if approvals must be independent.
- `CODEOWNERS` is advisory until branch protection or a ruleset requires code owner review.
