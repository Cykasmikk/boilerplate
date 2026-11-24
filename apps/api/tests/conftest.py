"""API test fixtures: an ASGI client bound to the transactional test context."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest

from agentic_api.main import create_app
from agentic_services.context import AppContext
from agentic_testing.fixtures import PASSWORD, TenantFixture

Login = Callable[..., Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def app(ctx: AppContext) -> Any:
    application = create_app(context=ctx)
    # The ASGI transport does not run lifespan events; the lifespan only does this.
    application.state.ctx = ctx
    return application


@pytest.fixture
async def anonymous(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


@pytest.fixture
async def login(app: Any) -> AsyncIterator[Login]:
    """Sign in through the real login endpoint. Returns a client that holds the
    session cookie and sends the CSRF header."""
    clients: list[httpx.AsyncClient] = []

    async def factory(tenant: TenantFixture, role: str = "admin") -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": tenant.users[role].email, "password": PASSWORD},
        )
        assert response.status_code == 200, response.text
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        return client

    yield factory
    for client in clients:
        await client.aclose()


@pytest.fixture
async def admin(login: Login, demo: TenantFixture) -> httpx.AsyncClient:
    return await login(demo, "admin")
