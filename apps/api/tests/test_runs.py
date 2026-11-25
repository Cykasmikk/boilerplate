"""Threads, runs, approvals and streaming through the HTTP API."""

from __future__ import annotations

from typing import Any

import httpx

from agentic_agents.samples import SAMPLE_DOCUMENTS
from agentic_api.sse import KEEPALIVE, RETRY_HINT, run_event_stream
from agentic_jobs.queue import InMemoryJobQueue
from agentic_runtime.llm.fake import FakeProvider
from agentic_runtime.llm.types import ChatResponse
from agentic_services.context import AppContext
from agentic_testing.fixtures import TenantFixture, parse_sse
from agentic_testing.runtime import say

V1 = "/api/v1"
QUESTION = "How many days of annual leave do employees get?"


async def new_thread(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.post(f"{V1}/threads", json={"agent": "research-assistant"})
    assert response.status_code == 201, response.text
    return dict(response.json())


async def start_run(
    client: httpx.AsyncClient, content: str = QUESTION, **extra: Any
) -> dict[str, Any]:
    thread = await new_thread(client)
    response = await client.post(
        f"{V1}/threads/{thread['id']}/runs", json={"content": content}, **extra
    )
    assert response.status_code == 202, response.text
    return dict(response.json())


async def upload_handbook(client: httpx.AsyncClient, jobs: InMemoryJobQueue) -> None:
    filename, text = SAMPLE_DOCUMENTS[0]
    response = await client.post(f"{V1}/documents", files={"file": (filename, text.encode())})
    assert response.status_code == 202, response.text
    await jobs.drain()


async def test_full_run_with_retrieval_approval_and_citations(
    admin: httpx.AsyncClient, jobs: InMemoryJobQueue
) -> None:
    await upload_handbook(admin, jobs)

    run = await start_run(admin)
    assert run["status"] == "queued"
    assert run["mode"] == "queued"
    assert run["prompt_name"] == "research_assistant"
    assert run["prompt_version"] == 0

    await jobs.drain()
    paused = (await admin.get(f"{V1}/runs/{run['id']}")).json()
    assert paused["status"] == "awaiting_approval"

    pending = (await admin.get(f"{V1}/approvals", params={"status": "pending"})).json()["items"]
    assert [a["tool_name"] for a in pending] == ["save_note"]
    assert pending[0]["run_id"] == run["id"]

    decided = await admin.post(
        f"{V1}/approvals/{pending[0]['id']}/decision", json={"decision": "approve"}
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == "approved"
    again = await admin.post(
        f"{V1}/approvals/{pending[0]['id']}/decision", json={"decision": "reject"}
    )
    assert again.status_code == 409

    await jobs.drain()
    done = (await admin.get(f"{V1}/runs/{run['id']}")).json()
    assert done["status"] == "completed"
    assert "25 days" in done["output"]["answer"]
    assert done["output"]["citations"][0]["title"] == "Employee Handbook"
    assert done["usage"]["input_tokens"] > 0
    assert done["usage"]["cost_usd"] > 0

    # The whole event history is replayable, in order, and ends the stream.
    stream = await admin.get(f"{V1}/runs/{run['id']}/events")
    assert stream.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(stream.text)
    types = [event["event"] for event in events]
    for expected in (
        "run.started",
        "tool_call.started",
        "tool_call.completed",
        "approval.required",
        "approval.resolved",
        "message.delta",
        "message.completed",
        "run.completed",
    ):
        assert expected in types
    assert types[-1] == "run.completed"
    assert types.index("approval.required") < types.index("approval.resolved")
    assert all(event["data"]["run_id"] == run["id"] for event in events)

    # Reconnecting with Last-Event-ID resumes after that event, without gaps.
    middle = events[types.index("approval.required")]
    resumed = parse_sse(
        (
            await admin.get(
                f"{V1}/runs/{run['id']}/events", headers={"Last-Event-ID": middle["id"]}
            )
        ).text
    )
    assert [e["id"] for e in resumed] == [
        e["id"] for e in events[types.index("approval.required") + 1 :]
    ]

    trace = (await admin.get(f"{V1}/runs/{run['id']}/trace")).json()
    assert [step["kind"] for step in trace["steps"]] == [
        "model",
        "tools",
        "model",
        "tools",
        "model",
    ]
    assert [(c["name"], c["status"]) for c in trace["tool_calls"]] == [
        ("retrieve", "completed"),
        ("save_note", "completed"),
    ]
    assert trace["approvals"][0]["status"] == "approved"
    assert trace["steps"][0]["request"]["tools"] == ["retrieve", "http_fetch", "save_note"]
    assert trace["steps"][-1]["model"] == "fake-chat"

    messages = (await admin.get(f"{V1}/threads/{run['thread_id']}/messages")).json()
    assert [m["role"] for m in messages] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]
    assert messages[1]["tool_calls"][0]["name"] == "retrieve"
    thread = (await admin.get(f"{V1}/threads/{run['thread_id']}")).json()
    assert thread["title"] == QUESTION  # titled from the first message

    # The approved tool saved a note, which was ingested as a new document.
    documents = (await admin.get(f"{V1}/documents")).json()["items"]
    assert any(d["filename"].startswith("note-") and d["status"] == "ready" for d in documents)

    usage = (await admin.get(f"{V1}/usage")).json()
    assert usage["totals"]["requests"] >= 4
    assert usage["by_model"][0]["key"] in ("fake-chat", "fake-embedding")
    assert any(bucket["label"] == "admin@demo.example.com" for bucket in usage["by_user"])

    audit = (
        await admin.get(f"{V1}/admin/audit-log", params={"action": "approval.approved"})
    ).json()
    assert audit["items"][0]["detail"]["tool"] == "save_note"


async def test_rejected_approval_lets_the_run_finish_without_the_tool(
    admin: httpx.AsyncClient, jobs: InMemoryJobQueue
) -> None:
    run = await start_run(admin)
    await jobs.drain()
    approval = (await admin.get(f"{V1}/approvals", params={"status": "pending"})).json()["items"][0]
    response = await admin.post(
        f"{V1}/approvals/{approval['id']}/decision",
        json={"decision": "reject", "reason": "no notes"},
    )
    assert response.json()["status"] == "rejected"
    await jobs.drain()

    trace = (await admin.get(f"{V1}/runs/{run['id']}/trace")).json()
    assert trace["run"]["status"] == "completed"
    assert trace["tool_calls"][-1]["status"] == "rejected"
    assert "no notes" in trace["tool_calls"][-1]["result"]


async def test_idempotency_key_replays_the_same_run(admin: httpx.AsyncClient) -> None:
    thread = await new_thread(admin)
    url = f"{V1}/threads/{thread['id']}/runs"
    headers = {"Idempotency-Key": "order-12345678"}  # gitleaks:allow (test fixture, not a secret)

    first = await admin.post(url, json={"content": "hello"}, headers=headers)
    second = await admin.post(url, json={"content": "hello"}, headers=headers)
    assert first.status_code == 202
    assert second.status_code == 200
    assert second.headers["Idempotent-Replayed"] == "true"
    assert second.json()["id"] == first.json()["id"]

    different = await admin.post(url, json={"content": "something else"}, headers=headers)
    assert different.status_code == 422
    assert different.json()["code"] == "unprocessable"


async def test_only_one_active_run_per_thread(admin: httpx.AsyncClient) -> None:
    thread = await new_thread(admin)
    url = f"{V1}/threads/{thread['id']}/runs"
    assert (await admin.post(url, json={"content": "first"})).status_code == 202
    conflict = await admin.post(url, json={"content": "second"})
    assert conflict.status_code == 409
    assert conflict.headers["content-type"] == "application/problem+json"


async def test_cancel_a_queued_run(admin: httpx.AsyncClient, jobs: InMemoryJobQueue) -> None:
    run = await start_run(admin)
    cancelled = await admin.post(f"{V1}/runs/{run['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    await jobs.drain()  # the queued job finds a finished run and does nothing
    assert (await admin.get(f"{V1}/runs/{run['id']}")).json()["status"] == "cancelled"
    events = parse_sse((await admin.get(f"{V1}/runs/{run['id']}/events")).text)
    assert events[-1]["event"] == "run.cancelled"
    # Cancelling again is a no-op, and the thread accepts a new run.
    assert (await admin.post(f"{V1}/runs/{run['id']}/cancel")).json()["status"] == "cancelled"
    retry = await admin.post(f"{V1}/threads/{run['thread_id']}/runs", json={"content": "again"})
    assert retry.status_code == 202


async def test_cancel_while_awaiting_approval_closes_the_tool_call(
    admin: httpx.AsyncClient, jobs: InMemoryJobQueue
) -> None:
    run = await start_run(admin)
    await jobs.drain()
    assert (await admin.post(f"{V1}/runs/{run['id']}/cancel")).json()["status"] == "cancelled"

    trace = (await admin.get(f"{V1}/runs/{run['id']}/trace")).json()
    assert trace["approvals"][0]["status"] == "rejected"
    assert trace["tool_calls"][-1]["status"] == "failed"
    # Every tool call has a result, so the thread stays valid for the next run.
    messages = (await admin.get(f"{V1}/threads/{run['thread_id']}/messages")).json()
    assert messages[-1]["role"] == "tool"
    follow_up = await admin.post(f"{V1}/threads/{run['thread_id']}/runs", json={"content": "next"})
    assert follow_up.status_code == 202
    await jobs.drain()
    assert (await admin.get(f"{V1}/runs/{follow_up.json()['id']}")).json()["status"] in (
        "awaiting_approval",
        "completed",
    )


async def test_failed_run_reports_a_safe_error(
    admin: httpx.AsyncClient, jobs: InMemoryJobQueue, fake_provider: FakeProvider
) -> None:
    fake_provider.enqueue(ChatResponse(finish_reason="refusal"))
    run = await start_run(admin)
    await jobs.drain()
    failed = (await admin.get(f"{V1}/runs/{run['id']}")).json()
    assert failed["status"] == "failed"
    assert failed["error_code"] == "model_refusal"
    events = parse_sse((await admin.get(f"{V1}/runs/{run['id']}/events")).text)
    assert events[-1]["data"]["error_code"] == "model_refusal"


async def test_inline_stream_endpoint_returns_events_on_the_same_response(
    admin: httpx.AsyncClient, ctx: AppContext, fake_provider: FakeProvider
) -> None:
    fake_provider.enqueue(
        say('{"answer": "Short inline answer", "citations": [], "confidence": 0.9}')
    )
    thread = await new_thread(admin)
    response = await admin.post(
        f"{V1}/threads/{thread['id']}/runs/stream", json={"content": "hi", "mode": "queued"}
    )
    assert response.status_code == 200
    events = parse_sse(response.text)
    assert events[0]["event"] == "run.started"
    assert events[-1]["event"] == "run.completed"
    run = (await admin.get(f"{V1}/runs/{events[0]['data']['run_id']}")).json()
    assert run["mode"] == "inline"
    await ctx.drain()


async def test_event_stream_keeps_alive_while_paused_and_synthesises_a_final_event(
    admin: httpx.AsyncClient, jobs: InMemoryJobQueue, ctx: AppContext, demo: TenantFixture
) -> None:
    run = await start_run(admin)
    await jobs.drain()
    run_id = run["id"]
    from uuid import UUID

    polls = 0

    async def disconnected() -> bool:
        nonlocal polls
        polls += 1
        return polls > 3

    stream = run_event_stream(
        ctx,
        tenant_id=demo.id,
        run_id=UUID(run_id),
        last_event_id="999999999999-0",
        is_disconnected=disconnected,
    )
    chunks = [chunk async for chunk in stream]
    assert chunks[0] == RETRY_HINT
    assert KEEPALIVE in chunks  # paused run: nothing new, the stream stays open

    # After the stream expired, a finished run still yields its terminal event.
    await admin.post(f"{V1}/runs/{run_id}/cancel")
    await ctx.kv.delete(ctx.events.stream(UUID(run_id)))
    final = parse_sse((await admin.get(f"{V1}/runs/{run_id}/events")).text)
    assert [e["event"] for e in final] == ["run.cancelled"]


async def test_thread_crud_and_privacy(
    admin: httpx.AsyncClient, login: Any, demo: TenantFixture
) -> None:
    thread = await new_thread(admin)
    renamed = await admin.patch(f"{V1}/threads/{thread['id']}", json={"title": "Renamed"})
    assert renamed.json()["title"] == "Renamed"
    assert [t["id"] for t in (await admin.get(f"{V1}/threads")).json()["items"]] == [thread["id"]]

    member = await login(demo, "member")
    assert (await member.get(f"{V1}/threads")).json()["items"] == []
    assert (await member.get(f"{V1}/threads/{thread['id']}")).status_code == 404
    assert (await member.get(f"{V1}/threads/{thread['id']}/messages")).status_code == 404
    hijack = await member.post(f"{V1}/threads/{thread['id']}/runs", json={"content": "hi"})
    assert hijack.status_code == 404

    assert (await admin.delete(f"{V1}/threads/{thread['id']}")).status_code == 204
    assert (await admin.get(f"{V1}/threads/{thread['id']}")).status_code == 404
    unknown = await admin.post(f"{V1}/threads", json={"agent": "no-such-agent"})
    assert unknown.status_code == 404


async def test_pagination_cursors(admin: httpx.AsyncClient) -> None:
    ids = [(await new_thread(admin))["id"] for _ in range(5)]
    first = (await admin.get(f"{V1}/threads", params={"limit": 2})).json()
    assert [t["id"] for t in first["items"]] == ids[:-3:-1]  # newest first
    second = (
        await admin.get(f"{V1}/threads", params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    third = (
        await admin.get(f"{V1}/threads", params={"limit": 2, "cursor": second["next_cursor"]})
    ).json()
    assert [t["id"] for t in second["items"] + third["items"]] == ids[2::-1]
    assert third["next_cursor"] is None
    ascending = (await admin.get(f"{V1}/threads", params={"order": "asc", "limit": 100})).json()
    assert [t["id"] for t in ascending["items"]] == ids
    assert (await admin.get(f"{V1}/threads", params={"cursor": "garbage"})).status_code == 400
    assert (await admin.get(f"{V1}/threads", params={"limit": 1000})).status_code == 422


async def test_agents_tools_and_prompt_versions(
    admin: httpx.AsyncClient, jobs: InMemoryJobQueue
) -> None:
    agents = (await admin.get(f"{V1}/agents")).json()
    assert [a["slug"] for a in agents] == ["research-assistant"]
    tools = {t["name"]: t for t in (await admin.get(f"{V1}/tools")).json()}
    assert tools["save_note"]["requires_approval"] is True
    assert tools["retrieve"]["input_schema"]["required"] == ["query"]

    base = f"{V1}/prompts/research_assistant/versions"
    assert (await admin.get(base)).json() == []
    bad = await admin.post(base, json={"template": "Hello {{ undefined_variable }}"})
    assert bad.status_code == 422
    created = await admin.post(base, json={"template": "You help {{ tenant_name }}. Be brief."})
    assert created.status_code == 201
    assert created.json()["version"] == 1
    assert created.json()["is_active"] is True

    run = await start_run(admin)
    assert run["prompt_version"] == 1
    await admin.post(f"{V1}/runs/{run['id']}/cancel")

    assert (await admin.post(f"{base}/0/activate")).status_code == 204
    assert (await admin.get(base)).json()[0]["is_active"] is False
    assert (await admin.post(f"{base}/1/activate")).status_code == 204
    assert (await admin.post(f"{base}/9/activate")).status_code == 404
    assert (await admin.get(f"{V1}/prompts/nope/versions")).status_code == 404
