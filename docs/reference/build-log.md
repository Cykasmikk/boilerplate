# Build log

Built and verified on Windows 11 (Docker Desktop, Linux containers) on 2026-11-24.

| Phase             | Gate                                                           | Result                                                                                                                       |
| ----------------- | -------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| 1 Scaffold        | `just setup`, `just lint`, `just typecheck`; boundaries active | pass (4 import-linter contracts kept)                                                                                        |
| 2 Data            | `just migrate`, `alembic check`, `just seed`, round trip       | pass ("No new upgrade operations detected"; 3 users, 3 documents ingested)                                                   |
| 3 API             | `just test` incl. cross tenant isolation                       | pass (53 API tests; `test_tenancy.py` proves 404 on 16 cross tenant operations)                                              |
| 4 Runtime         | runtime suite on FakeProvider incl. crash and resume           | pass (97 tests: tool call, multi step, max steps, budgets, approval pause/resume, cancel, fallback, 4 crash/resume cases)    |
| 5 RAG             | ingestion and hybrid search                                    | pass (`test_upload_ingest_and_hybrid_search`: PDF, DOCX, HTML, Markdown, text; top hit ranked first by both vector and text) |
| 6 Frontend        | `just gen-client-check` no diff; build; Vitest                 | pass (6 component tests)                                                                                                     |
| 7 Reference agent | `just test-e2e`, `just eval`                                   | pass (Playwright on desktop and phone viewports with axe WCAG 2.2 AA checks; evals 5/5)                                      |
| 8 Infra           | compose healthy; `helm lint`, `helm template`                  | pass (5 containers healthy; chart renders 16 objects, also with OpenShift on)                                                |
| 9 Final           | lint, typecheck, drift, migrate-check, eval, tests             | pass, with the coverage gap below                                                                                            |

Totals at the end: 173 Python tests passing, mypy strict clean on 117 source files.

## Known gaps

- **Coverage is 89%** against the 85% gate. Still thin: `agentic_core` logging,
  telemetry and the Redis store, `agentic_jobs` against real Redis, and the worker module.
- **Real providers were not called.** Only FakeProvider was exercised. The Anthropic,
  OpenAI compatible, Azure and Bedrock adapters are tested against mocked HTTP and stand in
  SDK clients, but have not been run against live APIs.
- **MCP** loading is tested with a stand in client, not against a real MCP server.
- **Security workflows** (CodeQL, Trivy, gitleaks, audits) are defined but have not been
  run, since the repository has not been pushed to GitHub. Expect to triage findings.
- **GitHub Actions** were not executed; action versions should be checked on first run.
- **Row level security** policies are not shipped (hook only). See ADR 0008.
- **Terraform** is a reference stub.
- **Fresh clone in a clean environment** (phase 9) was not repeated on a second machine.
- Not committed: the repository is initialised (`git init`) with no commits yet.

## Environment notes

- On Windows with the Microsoft Store Python, install uv with winget or the official
  installer, not `pip install uv` (the Store sandbox confuses uv's interpreter discovery).
- Use `127.0.0.1` rather than `localhost` in local URLs: Docker publishes on IPv4 and
  some clients try IPv6 first.
