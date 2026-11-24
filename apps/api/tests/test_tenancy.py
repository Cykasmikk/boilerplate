"""Tenant isolation: proof that one tenant can never reach another's data.

Covered at both layers: through the HTTP API with a valid credential of the
wrong tenant, and directly at the repository layer where isolation is enforced.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx
import pytest

from agentic_core.errors import NotFoundError
from agentic_db.models import Thread
from agentic_jobs.queue import InMemoryJobQueue
from agentic_services.context import AppContext
from agentic_testing.fixtures import TenantFactory, TenantFixture, bearer

V1 = "/api/v1"


@pytest.fixture
async def acme(make_tenant: TenantFactory) -> TenantFixture:
    return await make_tenant("acme")


@pytest.fixture
async def globex(make_tenant: TenantFactory) -> TenantFixture:
    return await make_tenant("globex")


async def _seed_acme(
    client: httpx.AsyncClient, headers: dict[str, str], jobs: InMemoryJobQueue
) -> dict[str, Any]:
    thread = (
        await client.post(f"{V1}/threads", json={"agent": "research-assistant"}, headers=headers)
    ).json()
    document = (
        await client.post(
            f"{V1}/documents",
            files={
                "file": (
                    "secret-plan.md",
                    b"# Acme secret plan\n\nProject Falcon launches in March.",
                )
            },
            headers=headers,
        )
    ).json()
    run = (
        await client.post(
            f"{V1}/threads/{thread['id']}/runs",
            json={"content": "What is Project Falcon?"},
            headers=headers,
        )
    ).json()
    await jobs.drain()
    approval = (await client.get(f"{V1}/approvals", headers=headers)).json()["items"][0]
    key = (
        await client.post(
            f"{V1}/admin/api-keys", json={"name": "ci", "role": "member"}, headers=headers
        )
    ).json()
    return {"thread": thread, "document": document, "run": run, "approval": approval, "key": key}


async def test_cross_tenant_reads_and_writes_fail_through_the_api(
    anonymous: httpx.AsyncClient,
    ctx: AppContext,
    acme: TenantFixture,
    globex: TenantFixture,
    jobs: InMemoryJobQueue,
) -> None:
    a, g = bearer(ctx, acme), bearer(ctx, globex)
    data = await _seed_acme(anonymous, a, jobs)
    thread_id, document_id, run_id = data["thread"]["id"], data["document"]["id"], data["run"]["id"]

    # Sanity: the owner can read everything.
    assert (await anonymous.get(f"{V1}/runs/{run_id}", headers=a)).status_code == 200

    # A Globex admin holds every permission, yet sees none of Acme's resources.
    # 404 (not 403) so that the existence of another tenant's ids is not revealed.
    for method, path, body in [
        ("GET", f"/threads/{thread_id}", None),
        ("PATCH", f"/threads/{thread_id}", {"title": "pwned"}),
        ("DELETE", f"/threads/{thread_id}", None),
        ("GET", f"/threads/{thread_id}/messages", None),
        ("GET", f"/threads/{thread_id}/runs", None),
        ("POST", f"/threads/{thread_id}/runs", {"content": "leak it"}),
        ("GET", f"/runs/{run_id}", None),
        ("GET", f"/runs/{run_id}/trace", None),
        ("GET", f"/runs/{run_id}/events", None),
        ("POST", f"/runs/{run_id}/cancel", None),
        ("POST", f"/approvals/{data['approval']['id']}/decision", {"decision": "approve"}),
        ("GET", f"/documents/{document_id}", None),
        ("DELETE", f"/documents/{document_id}", None),
        ("POST", f"/documents/{document_id}/reingest", None),
        ("DELETE", f"/admin/api-keys/{data['key']['id']}", None),
        ("PATCH", f"/admin/users/{acme.users['member'].id}", {"is_active": False}),
    ]:
        response = await anonymous.request(method, f"{V1}{path}", json=body, headers=g)
        assert response.status_code == 404, (
            f"{method} {path} -> {response.status_code} {response.text}"
        )

    # Lists and search only ever contain the caller's tenant.
    for path in ("/threads", "/documents", "/approvals", "/admin/api-keys", "/admin/audit-log"):
        assert (await anonymous.get(f"{V1}{path}", headers=g)).json()["items"] == [], path
    users = (await anonymous.get(f"{V1}/admin/users", headers=g)).json()["items"]
    assert {u["email"] for u in users} == {u.email for u in globex.users.values()}
    hits = (
        await anonymous.post(f"{V1}/documents/search", json={"query": "Project Falcon"}, headers=g)
    ).json()
    assert hits == []
    assert (await anonymous.get(f"{V1}/usage", headers=g)).json()["totals"]["requests"] == 0
    own_hits = (
        await anonymous.post(f"{V1}/documents/search", json={"query": "Project Falcon"}, headers=a)
    ).json()
    assert own_hits[0]["document_title"] == "Acme secret plan"

    # Nothing was changed by the attempts above.
    assert (await anonymous.get(f"{V1}/threads/{thread_id}", headers=a)).json()["title"] != "pwned"
    assert (await anonymous.get(f"{V1}/documents/{document_id}", headers=a)).status_code == 200

    # An Acme API key authenticates as Acme only.
    key_headers = {"X-API-Key": data["key"]["key"]}
    assert (
        await anonymous.get(f"{V1}/documents/{document_id}", headers=key_headers)
    ).status_code == 200
    assert (await anonymous.get(f"{V1}/admin/users", headers=key_headers)).status_code == 403


async def test_agent_retrieval_is_tenant_scoped(
    anonymous: httpx.AsyncClient,
    ctx: AppContext,
    acme: TenantFixture,
    globex: TenantFixture,
    jobs: InMemoryJobQueue,
) -> None:
    """The retrieve tool, running inside a Globex run, cannot surface Acme content."""
    a, g = bearer(ctx, acme), bearer(ctx, globex)
    await _seed_acme(anonymous, a, jobs)
    thread = (
        await anonymous.post(f"{V1}/threads", json={"agent": "research-assistant"}, headers=g)
    ).json()
    run = (
        await anonymous.post(
            f"{V1}/threads/{thread['id']}/runs",
            json={"content": "What is Project Falcon?"},
            headers=g,
        )
    ).json()
    await jobs.drain()
    trace = (await anonymous.get(f"{V1}/runs/{run['id']}/trace", headers=g)).json()
    retrieve = next(call for call in trace["tool_calls"] if call["name"] == "retrieve")
    assert retrieve["result"] == '{"results": []}'
    assert "Falcon" not in str(trace["tool_calls"][0]["result"])


async def test_repository_layer_enforces_isolation(
    ctx: AppContext, acme: TenantFixture, globex: TenantFixture
) -> None:
    async with ctx.database.unit_of_work(acme.id) as uow:
        agent = await uow.agents.get_by_slug("research-assistant")
        assert agent is not None
        thread = await uow.threads.add(Thread(agent_id=agent.id, user_id=acme.users["admin"].id))
        thread_id: UUID = thread.id

    async with ctx.database.unit_of_work(globex.id) as uow:
        # Even with the exact primary key, another tenant's row is invisible.
        assert await uow.threads.get(thread_id) is None
        assert await uow.threads.one_or_none(Thread.id == thread_id) is None
        assert await uow.threads.list() == []
        assert await uow.threads.count() == 0
        with pytest.raises(NotFoundError):
            await uow.threads.require(thread_id)
        assert await uow.users.get(acme.users["admin"].id) is None
        assert await uow.users.get_by_email(acme.users["admin"].email) is None

        # Writes are always stamped with the unit of work's tenant, even if the
        # caller tries to set another tenant id explicitly.
        globex_agent = await uow.agents.get_by_slug("research-assistant")
        assert globex_agent is not None
        forged = Thread(agent_id=globex_agent.id, tenant_id=acme.id)
        await uow.threads.add(forged)
        assert forged.tenant_id == globex.id

    async with ctx.database.unit_of_work(acme.id) as uow:
        assert [t.id for t in await uow.threads.list()] == [thread_id]


async def test_unknown_tenant_in_token_is_rejected(
    anonymous: httpx.AsyncClient, ctx: AppContext, acme: TenantFixture
) -> None:
    assert ctx.dev_issuer is not None
    token = ctx.dev_issuer.issue(subject="x", email="eve@evil.example.com", tenant="does-not-exist")
    response = await anonymous.get(f"{V1}/threads", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403
