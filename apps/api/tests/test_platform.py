"""Cross cutting behaviour: health, error contract, headers, limits, OpenAPI snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agentic_api.main import create_app
from agentic_services.context import AppContext
from agentic_services.runs.service import RunService
from agentic_testing.fixtures import TenantFixture

V1 = "/api/v1"
OPENAPI_SNAPSHOT = Path(__file__).parents[3] / "packages" / "ts" / "api-client" / "openapi.json"


def client_for(app: Any, **kwargs: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, **kwargs), base_url="http://test"
    )


async def test_health_endpoints(
    anonymous: httpx.AsyncClient, ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await anonymous.get("/healthz")).json() == {
        "status": "ok",
        "checks": {},
        "version": None,
    }
    ready = await anonymous.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"database": "ok", "redis": "ok", "migrations": "ok"}

    async def down() -> bool:
        raise ConnectionError("redis is gone")

    monkeypatch.setattr(ctx.kv, "ping", down)
    degraded = await anonymous.get("/readyz")
    assert degraded.status_code == 503
    assert degraded.json()["status"] == "degraded"
    assert degraded.json()["checks"]["redis"] == "failed"
    assert (await anonymous.get("/healthz")).status_code == 200  # liveness is unaffected


async def test_errors_are_problem_details(
    admin: httpx.AsyncClient, anonymous: httpx.AsyncClient
) -> None:
    missing = await anonymous.get("/api/v1/nope")
    assert missing.status_code == 404
    assert missing.headers["content-type"] == "application/problem+json"
    assert missing.json()["code"] == "resource_not_found"
    assert (await anonymous.delete("/healthz")).json()["status"] == 405

    not_found = await admin.get(f"{V1}/runs/01939a2e-0000-7000-8000-000000000000")
    body = not_found.json()
    assert body["type"] == "urn:problem:not_found"
    assert body["title"] == "Resource not found"
    assert body["status"] == 404
    assert body["instance"].startswith("/api/v1/runs/")
    assert body["request_id"] == not_found.headers["x-request-id"]

    invalid = await admin.post(f"{V1}/threads", json={"agent": "NOT VALID", "title": "x" * 500})
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "validation_error"
    assert {e["location"] for e in invalid.json()["errors"]} == {"body.agent", "body.title"}
    assert (await admin.get(f"{V1}/runs/not-a-uuid")).status_code == 422
    assert (
        await admin.get(f"{V1}/usage", params={"start": "2026-02-01", "end": "2026-01-01"})
    ).status_code == 400


async def test_unexpected_errors_never_leak_details(
    ctx: AppContext, login: Any, demo: TenantFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def explode(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("password=hunter2 at /srv/app/secret.py")

    monkeypatch.setattr(RunService, "list_threads", explode)
    app = create_app(context=ctx)
    app.state.ctx = ctx
    admin = await login(demo)
    async with client_for(app, raise_app_exceptions=False) as client:
        response = await client.get(f"{V1}/threads", cookies=admin.cookies)
    assert response.status_code == 500
    assert response.json() == {
        "type": "urn:problem:internal_error",
        "title": "Internal server error",
        "status": 500,
        "instance": "/api/v1/threads",
        "code": "internal_error",
        "request_id": response.headers["x-request-id"],
    }
    assert "hunter2" not in response.text


async def test_security_headers_and_request_ids(anonymous: httpx.AsyncClient) -> None:
    response = await anonymous.get("/healthz", headers={"X-Request-ID": "trace-abc-12345"})
    assert response.headers["x-request-id"] == "trace-abc-12345"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "strict-transport-security" not in response.headers  # plain http in tests

    # A request id that is not plainly safe is replaced, never reflected.
    hostile = await anonymous.get("/healthz", headers={"X-Request-ID": "x\r\nSet-Cookie: a=b"})
    assert hostile.headers["x-request-id"] != "x\r\nSet-Cookie: a=b"
    assert len(hostile.headers["x-request-id"]) == 32
    docs = await anonymous.get("/api/docs")
    assert docs.status_code == 200
    assert "content-security-policy" not in docs.headers


async def test_request_bodies_are_size_limited(admin: httpx.AsyncClient) -> None:
    huge = await admin.post(
        f"{V1}/threads",
        content=b'{"agent": "' + b"a" * 2_000_000 + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert huge.status_code == 413
    assert huge.json()["code"] == "payload_too_large"

    async def chunks() -> Any:
        for _ in range(40):
            yield b"x" * 65_536

    streamed = await admin.post(
        f"{V1}/threads", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert streamed.status_code == 413


async def test_rate_limits_per_user(ctx: AppContext, admin: httpx.AsyncClient) -> None:
    ctx.settings.rate_limit_user_per_minute = 3
    try:
        statuses = [(await admin.get(f"{V1}/agents")).status_code for _ in range(5)]
    finally:
        ctx.settings.rate_limit_user_per_minute = 10_000
    assert statuses[-1] == 429
    assert statuses.count(200) <= 3
    limited = await admin.get(f"{V1}/agents")
    assert limited.status_code in (200, 429)


async def test_run_creation_rate_limit(ctx: AppContext, admin: httpx.AsyncClient) -> None:
    ctx.settings.rate_limit_runs_per_minute = 1
    try:
        first = (await admin.post(f"{V1}/threads", json={"agent": "research-assistant"})).json()
        second = (await admin.post(f"{V1}/threads", json={"agent": "research-assistant"})).json()
        assert (
            await admin.post(f"{V1}/threads/{first['id']}/runs", json={"content": "a"})
        ).status_code == 202
        limited = await admin.post(f"{V1}/threads/{second['id']}/runs", json={"content": "b"})
    finally:
        ctx.settings.rate_limit_runs_per_minute = 10_000
    assert limited.status_code == 429
    assert limited.json()["retry_after"] >= 1


async def test_cors_and_trusted_hosts(ctx: AppContext) -> None:
    ctx.settings.cors_allowed_origins = ["https://app.example.com"]
    ctx.settings.trusted_hosts = ["test", "api.example.com"]
    try:
        app = create_app(context=ctx)
        app.state.ctx = ctx
    finally:
        ctx.settings.cors_allowed_origins = []
        ctx.settings.trusted_hosts = ["*"]
    async with client_for(app) as client:
        preflight = {
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-csrf-token",
        }
        allowed = await client.options(
            f"{V1}/threads", headers={"Origin": "https://app.example.com", **preflight}
        )
        assert allowed.headers["access-control-allow-origin"] == "https://app.example.com"
        assert allowed.headers["access-control-allow-credentials"] == "true"
        denied = await client.options(
            f"{V1}/threads", headers={"Origin": "https://evil.example.com", **preflight}
        )
        assert "access-control-allow-origin" not in denied.headers
        assert (
            await client.get("/healthz", headers={"Host": "evil.example.com"})
        ).status_code == 400
        assert (
            await client.get("/healthz", headers={"Host": "api.example.com"})
        ).status_code == 200


async def test_production_disables_docs_and_requires_safe_settings(ctx: AppContext) -> None:
    from pydantic import ValidationError

    from agentic_testing.fixtures import make_settings

    with pytest.raises(ValidationError, match="SECRET_KEY"):
        make_settings(
            "postgresql+asyncpg://x/y", environment="prod", secret_key="dev-only-change-me"
        )
    with pytest.raises(ValidationError, match="AUTH_MODE must be 'oidc'"):
        make_settings(
            "postgresql+asyncpg://x/y",
            environment="prod",
            public_base_url="https://app.example.com",
        )
    safe = {
        "environment": "prod",
        "public_base_url": "https://app.example.com",
        "auth_mode": "oidc",
        "oidc_issuer": "https://idp.example.com",
        "oidc_client_id": "web",
    }
    # A real model without a price makes every run cost $0, so RUN_MAX_COST_USD
    # would never stop it (OWASP LLM06:2026 hard spending caps).
    with pytest.raises(ValidationError, match=r"LLM_PRICING needs an entry.*openai:gpt-x"):
        make_settings(
            "postgresql+asyncpg://x/y",
            llm_model_default="openai:gpt-x",
            openai_api_key="k",
            **safe,
        )
    production = make_settings("postgresql+asyncpg://x/y", **safe)
    app = create_app(production, context=ctx)
    app.state.ctx = ctx
    async with client_for(app) as client:
        assert (await client.get("/api/docs")).status_code == 404
        assert (await client.get("/api/openapi.json")).status_code == 404
        health = await client.get("/healthz")
        assert "max-age=63072000" in health.headers["strict-transport-security"]


def test_prices_match_dated_snapshot_ids() -> None:
    from agentic_testing.fixtures import make_settings

    settings = make_settings(
        "postgresql+asyncpg://x/y",
        llm_pricing={
            "gpt-5.4": {"input": 2.0, "output": 8.0},
            "gpt-5.4-mini": {"input": 0.5, "output": 2.0},
        },
    )
    # Providers bill under dated ids; before, these priced at $0 and the cost cap never fired.
    assert settings.price_for("gpt-5.4-mini-2026-03-17").input == 0.5
    assert settings.price_for("gpt-5.4-2026-03-05").input == 2.0
    assert settings.price_for("gpt-5.4-mini").input == 0.5
    assert settings.price_for("gpt-5.40").input == 0.0  # no accidental prefix match
    assert settings.price_for("other").input == 0.0


def test_openapi_matches_the_committed_contract(app: Any) -> None:
    """Contract test. If this fails the API changed: run `just gen-client` and
    review the diff of openapi.json and the generated TypeScript client."""
    current = json.loads(json.dumps(app.openapi(), sort_keys=True))
    committed = json.loads(OPENAPI_SNAPSHOT.read_text(encoding="utf-8"))
    assert current == committed


def test_openapi_exposes_typed_run_events(app: Any) -> None:
    schema = app.openapi()
    event = schema["components"]["schemas"]["RunEvent"]
    assert event["discriminator"]["propertyName"] == "type"
    assert set(event["discriminator"]["mapping"]) == {
        "run.started", "message.delta", "message.completed", "tool_call.started", "tool_call.completed",
        "approval.required", "approval.resolved", "step.completed", "run.completed", "run.failed", "run.cancelled",
    }  # fmt: skip
    events_route = schema["paths"]["/api/v1/runs/{run_id}/events"]["get"]
    assert events_route["operationId"] == "stream_run_events"
    assert events_route["responses"]["200"]["content"]["text/event-stream"]["schema"] == {
        "$ref": "#/components/schemas/RunEvent"
    }
    operation_ids = [op["operationId"] for path in schema["paths"].values() for op in path.values()]
    assert len(operation_ids) == len(set(operation_ids))
