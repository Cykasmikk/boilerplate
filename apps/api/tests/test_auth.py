"""Authentication: dev login, sessions and CSRF, bearer tokens, API keys, OIDC."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
import respx
from sqlalchemy.ext.asyncio import AsyncEngine

from agentic_api.main import create_app
from agentic_core.kv import MemoryStore
from agentic_core.settings import Settings
from agentic_db.uow import Database
from agentic_jobs.queue import InMemoryJobQueue
from agentic_runtime.llm.fake import FakeProvider
from agentic_runtime.llm.registry import ModelRegistry
from agentic_services.auth.oidc import pkce_challenge, safe_return_path
from agentic_services.auth.tokens import DevIssuer
from agentic_services.context import AppContext, create_context
from agentic_testing.fixtures import PASSWORD, TenantFactory, TenantFixture, bearer, make_settings

V1 = "/api/v1"


# --------------------------------------------------------------------------- dev login
async def test_login_sets_a_hardened_session_cookie(
    anonymous: httpx.AsyncClient, demo: TenantFixture
) -> None:
    assert (await anonymous.get(f"{V1}/auth/config")).json() == {
        "mode": "dev",
        "oidc_login_url": None,
        "provider_name": None,
    }
    response = await anonymous.post(
        f"{V1}/auth/login", json={"email": "ADMIN@demo.example.com", "password": PASSWORD}
    )
    assert response.status_code == 200
    me = response.json()
    assert me["email"] == "admin@demo.example.com"
    assert me["roles"] == ["admin"]
    assert "admin:users" in me["permissions"]
    assert me["tenant"]["slug"] == "demo"
    assert me["auth_method"] == "session"

    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("session=")
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie

    again = await anonymous.get(f"{V1}/auth/me")
    assert again.json()["csrf_token"] == me["csrf_token"]


async def test_login_failures_are_indistinguishable(
    anonymous: httpx.AsyncClient, demo: TenantFixture
) -> None:
    wrong = await anonymous.post(
        f"{V1}/auth/login", json={"email": "admin@demo.example.com", "password": "nope"}
    )
    unknown = await anonymous.post(
        f"{V1}/auth/login", json={"email": "ghost@demo.example.com", "password": "nope"}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"] == "invalid email or password"
    assert wrong.headers["www-authenticate"] == "Bearer"
    malformed = await anonymous.post(
        f"{V1}/auth/login", json={"email": "not-an-email", "password": "x"}
    )
    assert malformed.status_code == 422
    assert malformed.json()["errors"][0]["location"] == "body.email"


async def test_login_is_rate_limited_per_email(
    anonymous: httpx.AsyncClient, demo: TenantFixture
) -> None:
    body = {"email": "member@demo.example.com", "password": "wrong"}
    statuses = [
        (await anonymous.post(f"{V1}/auth/login", json=body)).status_code for _ in range(11)
    ]
    assert statuses == [401] * 10 + [429]
    limited = await anonymous.post(f"{V1}/auth/login", json={**body, "password": PASSWORD})
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0


async def test_csrf_token_is_required_for_cookie_sessions(admin: httpx.AsyncClient) -> None:
    token = admin.headers.pop("X-CSRF-Token")
    assert (await admin.get(f"{V1}/threads")).status_code == 200  # safe methods need no token
    denied = await admin.post(f"{V1}/threads", json={"agent": "research-assistant"})
    assert denied.status_code == 403
    assert denied.json()["detail"] == "missing or invalid CSRF token"
    forged = await admin.post(
        f"{V1}/threads", json={"agent": "research-assistant"}, headers={"X-CSRF-Token": "guess"}
    )
    assert forged.status_code == 403
    allowed = await admin.post(
        f"{V1}/threads", json={"agent": "research-assistant"}, headers={"X-CSRF-Token": token}
    )
    assert allowed.status_code == 201


async def test_logout_ends_the_session(admin: httpx.AsyncClient) -> None:
    assert (await admin.post(f"{V1}/auth/logout")).status_code == 204
    assert (await admin.get(f"{V1}/auth/me")).status_code == 401


async def test_deactivated_users_lose_access_immediately(
    admin: httpx.AsyncClient, login: Any, demo: TenantFixture
) -> None:
    member = await login(demo, "member")
    assert (await member.get(f"{V1}/auth/me")).status_code == 200
    disable = await admin.patch(
        f"{V1}/admin/users/{demo.users['member'].id}", json={"is_active": False}
    )
    assert disable.json()["is_active"] is False
    assert (await member.get(f"{V1}/auth/me")).status_code == 401
    relogin = await member.post(
        f"{V1}/auth/login", json={"email": demo.users["member"].email, "password": PASSWORD}
    )
    assert relogin.status_code == 401


# --------------------------------------------------------------------------- bearer
async def test_dev_issuer_bearer_tokens(
    anonymous: httpx.AsyncClient, ctx: AppContext, demo: TenantFixture
) -> None:
    issued = await anonymous.post(
        f"{V1}/auth/token", json={"email": demo.users["member"].email, "password": PASSWORD}
    )
    assert issued.status_code == 200
    token = issued.json()["access_token"]
    anonymous.cookies.clear()

    me = await anonymous.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["auth_method"] == "bearer"
    assert me.json()["csrf_token"] is None
    # Bearer callers are not subject to CSRF (browsers never attach the header).
    created = await anonymous.post(
        f"{V1}/threads",
        json={"agent": "research-assistant"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert created.status_code == 201

    jwks = (await anonymous.get(f"{V1}/auth/.well-known/jwks.json")).json()
    assert jwks["keys"][0]["kty"] == "RSA"
    assert "d" not in jwks["keys"][0]  # public key only


@pytest.mark.parametrize(
    "case", ["garbage", "other_key", "expired", "alg_none", "hs256", "wrong_audience"]
)
async def test_invalid_bearer_tokens_are_rejected(
    anonymous: httpx.AsyncClient, ctx: AppContext, demo: TenantFixture, case: str
) -> None:
    assert ctx.dev_issuer is not None
    user = demo.users["admin"]
    claims = {
        "iss": "http://test",
        "aud": "agentic",
        "sub": "s",
        "email": user.email,
        "iat": int(time.time()),
        "exp": int(time.time()) + 60,
    }
    tokens = {
        "garbage": "not.a.jwt",
        "other_key": DevIssuer("http://test", audience="agentic").issue(
            subject="s", email=user.email
        ),
        "expired": ctx.dev_issuer.issue(subject="s", email=user.email, ttl_seconds=-120),
        "alg_none": jwt.encode(claims, key="", algorithm="none"),
        "hs256": jwt.encode(
            claims, key="a-shared-secret-that-is-long-enough-for-hs256", algorithm="HS256"
        ),
        "wrong_audience": DevIssuer("http://test", audience="someone-else").issue(
            subject="s", email=user.email
        ),
    }
    response = await anonymous.get(
        f"{V1}/auth/me", headers={"Authorization": f"Bearer {tokens[case]}"}
    )
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"


async def test_first_bearer_login_provisions_a_user_with_the_default_role(
    anonymous: httpx.AsyncClient, ctx: AppContext, demo: TenantFixture
) -> None:
    assert ctx.dev_issuer is not None
    token = ctx.dev_issuer.issue(
        subject="idp|new-hire", email="New.Hire@demo.example.com", name="New Hire", tenant="demo"
    )
    me = (await anonymous.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {token}"})).json()
    assert me["email"] == "new.hire@demo.example.com"
    assert me["display_name"] == "New Hire"
    assert me["roles"] == ["member"]
    again = (
        await anonymous.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {token}"})
    ).json()
    assert again["user_id"] == me["user_id"]
    no_email = ctx.dev_issuer.issue(subject="idp|anon", email="", tenant="demo")
    assert (
        await anonymous.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {no_email}"})
    ).status_code == 401


# --------------------------------------------------------------------------- API keys
async def test_api_key_lifecycle(admin: httpx.AsyncClient, anonymous: httpx.AsyncClient) -> None:
    created = await admin.post(
        f"{V1}/admin/api-keys", json={"name": "ci pipeline", "role": "viewer"}
    )
    assert created.status_code == 201
    body = created.json()
    secret = body["key"]
    assert secret.startswith(f"ak_{body['prefix']}_")
    assert body["expires_at"] is not None

    listed = (await admin.get(f"{V1}/admin/api-keys")).json()["items"]
    assert [k["name"] for k in listed] == ["ci pipeline"]
    assert "key" not in listed[0]  # the secret is shown exactly once

    for headers in ({"X-API-Key": secret}, {"Authorization": f"Bearer {secret}"}):
        me = (await anonymous.get(f"{V1}/auth/me", headers=headers)).json()
        assert me["auth_method"] == "api_key"
        assert me["user_id"] is None
        assert me["roles"] == ["viewer"]
    assert (await anonymous.get(f"{V1}/agents", headers={"X-API-Key": secret})).status_code == 200
    forbidden = await anonymous.post(
        f"{V1}/threads", json={"agent": "research-assistant"}, headers={"X-API-Key": secret}
    )
    assert forbidden.status_code == 403
    assert "threads:write" in forbidden.json()["detail"]

    for bad in (
        secret[:-4] + "0000",
        "ak_deadbeef_whatever",
        "ak_malformed",
        f"ak_{body['prefix']}_",
    ):
        assert (await anonymous.get(f"{V1}/auth/me", headers={"X-API-Key": bad})).status_code == 401

    revoked = await admin.delete(f"{V1}/admin/api-keys/{body['id']}")
    assert revoked.json()["revoked_at"] is not None
    assert (await anonymous.get(f"{V1}/auth/me", headers={"X-API-Key": secret})).status_code == 401
    assert (
        await admin.delete(f"{V1}/admin/api-keys/{body['id']}")
    ).status_code == 200  # idempotent
    used = (await admin.get(f"{V1}/admin/api-keys")).json()["items"][0]
    assert used["last_used_at"] is not None

    assert (
        await admin.post(f"{V1}/admin/api-keys", json={"name": "x", "role": "nope"})
    ).status_code == 422


# --------------------------------------------------------------------------- OIDC
ISSUER = "https://idp.example.test"
CLIENT_ID = "agentic-web"


@pytest.fixture
async def oidc(
    postgres_url: str, engine: AsyncEngine, database: Database, make_tenant: TenantFactory
) -> AsyncIterator[tuple[httpx.AsyncClient, DevIssuer, Settings]]:
    """An app in OIDC mode, with a local key pair standing in for the identity provider."""
    settings = make_settings(
        postgres_url,
        auth_mode="oidc",
        oidc_issuer=ISSUER,
        oidc_client_id=CLIENT_ID,
        oidc_client_secret="client-secret",
        oidc_roles_claim="groups",
        auth_admin_emails=["boss@corp.example.com"],
    )
    await make_tenant(settings.auth_default_tenant)
    context = await create_context(
        settings,
        engine=engine,
        database=database,
        kv=MemoryStore(),
        jobs=InMemoryJobQueue(),
        models=ModelRegistry(settings, providers={"fake": FakeProvider()}),
        connect_mcp=False,
    )
    app = create_app(context=context)
    app.state.ctx = context
    idp = DevIssuer(ISSUER, audience=CLIENT_ID)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, idp, settings
    await context.aclose()


def _mock_idp(idp: DevIssuer, id_token: dict[str, str]) -> None:
    respx.get(f"{ISSUER}/.well-known/openid-configuration").respond(
        json={
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/keys",
        }
    )
    respx.get(f"{ISSUER}/keys").respond(json=idp.jwks())

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        assert form["grant_type"] == ["authorization_code"]
        assert form["client_secret"] == ["client-secret"]
        assert pkce_challenge(form["code_verifier"][0]) == id_token["challenge"]
        if form["code"] != ["good-code"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"id_token": id_token["value"], "token_type": "Bearer"})

    respx.post(f"{ISSUER}/token").mock(side_effect=token_endpoint)


@respx.mock
async def test_oidc_authorization_code_flow_with_pkce(
    oidc: tuple[httpx.AsyncClient, DevIssuer, Settings],
) -> None:
    client, idp, _settings = oidc
    id_token: dict[str, str] = {}
    _mock_idp(idp, id_token)

    config = (await client.get(f"{V1}/auth/config")).json()
    assert config == {
        "mode": "oidc",
        "oidc_login_url": "/api/v1/auth/oidc/login",
        "provider_name": "Single sign on",
    }
    # Password login is off in OIDC mode.
    assert (
        await client.post(f"{V1}/auth/login", json={"email": "a@b.co", "password": "x"})
    ).status_code == 403
    assert (await client.get(f"{V1}/auth/.well-known/jwks.json")).status_code == 404

    start = await client.get(f"{V1}/auth/oidc/login", params={"return_to": "/documents"})
    assert start.status_code == 302
    location = urlsplit(start.headers["location"])
    query = {key: values[0] for key, values in parse_qs(location.query).items()}
    assert f"{location.scheme}://{location.netloc}{location.path}" == f"{ISSUER}/authorize"
    assert query["response_type"] == "code"
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == "http://test/api/v1/auth/oidc/callback"
    assert query["code_challenge_method"] == "S256"
    assert "openid" in query["scope"]

    id_token["challenge"] = query["code_challenge"]
    id_token["value"] = idp.issue(
        subject="idp|42",
        email="boss@corp.example.com",
        name="The Boss",
        extra_claims={"nonce": query["nonce"], "groups": ["viewer", "unknown-group"]},
    )
    bad_code = await client.get(
        f"{V1}/auth/oidc/callback", params={"code": "bad-code", "state": query["state"]}
    )
    assert bad_code.status_code == 401
    # The state was consumed by the failed attempt: it is single use.
    replay = await client.get(
        f"{V1}/auth/oidc/callback", params={"code": "good-code", "state": query["state"]}
    )
    assert replay.status_code == 401

    start = await client.get(f"{V1}/auth/oidc/login", params={"return_to": "//evil.example.com"})
    query = {k: v[0] for k, v in parse_qs(urlsplit(start.headers["location"]).query).items()}
    id_token["challenge"] = query["code_challenge"]
    id_token["value"] = idp.issue(
        subject="idp|42",
        email="boss@corp.example.com",
        name="The Boss",
        extra_claims={"nonce": query["nonce"], "groups": ["viewer", "unknown-group"]},
    )
    callback = await client.get(
        f"{V1}/auth/oidc/callback", params={"code": "good-code", "state": query["state"]}
    )
    assert callback.status_code == 303
    assert callback.headers["location"] == "/"  # the open redirect attempt was neutralised
    assert "httponly" in callback.headers["set-cookie"].lower()

    me = (await client.get(f"{V1}/auth/me")).json()
    assert me["email"] == "boss@corp.example.com"
    assert me["auth_method"] == "session"
    # Roles are mirrored from the configured claim; unknown groups are ignored.
    assert me["roles"] == ["viewer"]

    # The same provider's access tokens work as API bearer tokens.
    client.cookies.clear()
    api_token = idp.issue(subject="idp|42", email="boss@corp.example.com")
    bearer_me = await client.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {api_token}"})
    assert bearer_me.json()["user_id"] == me["user_id"]
    stranger = DevIssuer(ISSUER, audience=CLIENT_ID).issue(subject="x", email="x@corp.example.com")
    assert (
        await client.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {stranger}"})
    ).status_code == 401


@respx.mock
async def test_oidc_rejects_a_token_with_the_wrong_nonce(
    oidc: tuple[httpx.AsyncClient, DevIssuer, Settings],
) -> None:
    client, idp, _settings = oidc
    id_token: dict[str, str] = {}
    _mock_idp(idp, id_token)
    start = await client.get(f"{V1}/auth/oidc/login")
    query = {k: v[0] for k, v in parse_qs(urlsplit(start.headers["location"]).query).items()}
    id_token["challenge"] = query["code_challenge"]
    id_token["value"] = idp.issue(
        subject="s", email="a@corp.example.com", extra_claims={"nonce": "replayed"}
    )
    response = await client.get(
        f"{V1}/auth/oidc/callback", params={"code": "good-code", "state": query["state"]}
    )
    assert response.status_code == 401


@respx.mock
async def test_oidc_provider_outage_is_a_503(
    oidc: tuple[httpx.AsyncClient, DevIssuer, Settings],
) -> None:
    client, _idp, _settings = oidc
    respx.get(f"{ISSUER}/.well-known/openid-configuration").mock(
        side_effect=httpx.ConnectError("down")
    )
    assert (await client.get(f"{V1}/auth/oidc/login")).status_code == 503


@respx.mock
async def test_oidc_unverified_email_cannot_take_over_or_become_admin(
    oidc: tuple[httpx.AsyncClient, DevIssuer, Settings],
) -> None:
    client, idp, _settings = oidc
    _mock_idp(idp, {})

    async def me(subject: str, **claims: Any) -> httpx.Response:
        email = str(claims.pop("email", ""))
        token = idp.issue(subject=subject, email=email, extra_claims=claims)
        return await client.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {token}"})

    # An address on AUTH_ADMIN_EMAILS without email_verified gets the default role.
    unverified = await me("idp|squatter", email="boss@corp.example.com", email_verified=False)
    assert unverified.status_code == 200
    assert unverified.json()["roles"] == ["member"]

    # The account now exists; another identity cannot link to it, verified or not.
    for verified in (False, True, "true"):
        refused = await me("idp|attacker", email="boss@corp.example.com", email_verified=verified)
        assert refused.status_code == 403

    # An empty email_verified claim (as when a provider omits it) counts as unverified.
    victim = await me("idp|victim", email="victim@corp.example.com")  # verified by default
    assert victim.status_code == 200
    no_claim = await me("idp|attacker2", email="victim@corp.example.com", email_verified=None)
    assert no_claim.status_code == 403

    # preferred_username is never treated as an email address.
    spoofed = await me("idp|spoof", preferred_username="victim@corp.example.com")
    assert spoofed.status_code == 401


@respx.mock
async def test_oidc_verified_admin_email_is_promoted(
    oidc: tuple[httpx.AsyncClient, DevIssuer, Settings],
) -> None:
    client, idp, _settings = oidc
    _mock_idp(idp, {})
    token = idp.issue(subject="idp|boss", email="Boss@corp.example.com")
    me = await client.get(f"{V1}/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["roles"] == ["admin"]


def test_safe_return_path() -> None:
    assert safe_return_path("/threads/1?x=1") == "/threads/1?x=1"
    for hostile in (
        None,
        "",
        "https://evil.example.com",
        "//evil.example.com",
        "/\\evil",
        "relative",
    ):
        assert safe_return_path(hostile) == "/"


async def test_bearer_helper_for_other_tenants(
    anonymous: httpx.AsyncClient, ctx: AppContext, make_tenant: TenantFactory
) -> None:
    other = await make_tenant("initech")
    me = (await anonymous.get(f"{V1}/auth/me", headers=bearer(ctx, other, "viewer"))).json()
    assert me["tenant"]["slug"] == "initech"
    assert me["roles"] == ["viewer"]
