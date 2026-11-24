"""OpenID Connect authorization code flow with PKCE, run by the backend.

The API is the OAuth client (a "backend for frontend"): the browser is sent to
the identity provider, comes back to ``/api/v1/auth/oidc/callback`` with a
code, and the API exchanges it server side and sets a session cookie. No token
is ever exposed to browser JavaScript.

Works with any compliant provider: Entra ID, Okta, Auth0, Keycloak, Cognito,
Google, Ping. SAML only providers can be bridged with Keycloak or Dex.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any
from urllib.parse import urlencode

import httpx

from agentic_core.errors import AuthenticationError, ServiceUnavailableError
from agentic_core.kv import KeyValueStore
from agentic_core.logging import get_logger
from agentic_core.security import constant_time_equals, generate_token
from agentic_core.settings import Settings
from agentic_services.auth.tokens import JwksVerifier

log = get_logger(__name__)

CALLBACK_PATH = "/api/v1/auth/oidc/callback"
_STATE_TTL_SECONDS = 600


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def safe_return_path(candidate: str | None) -> str:
    """Only allow same site relative paths, which rules out open redirects."""
    if not candidate or not candidate.startswith("/") or candidate.startswith(("//", "/\\")):
        return "/"
    return candidate


class OidcClient:
    def __init__(
        self, settings: Settings, http: httpx.AsyncClient, kv: KeyValueStore, verifier: JwksVerifier
    ) -> None:
        self._settings = settings
        self._http = http
        self._kv = kv
        self._verifier = verifier

    @property
    def redirect_uri(self) -> str:
        return self._settings.public_base_url.rstrip("/") + CALLBACK_PATH

    async def authorization_url(self, return_to: str | None) -> str:
        discovery = await self._verifier.discovery()
        state, nonce, verifier = generate_token(24), generate_token(24), generate_token(48)
        await self._kv.set(
            f"oidc:state:{state}",
            json.dumps(
                {"nonce": nonce, "verifier": verifier, "return_to": safe_return_path(return_to)}
            ),
            ttl=_STATE_TTL_SECONDS,
        )
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._settings.oidc_client_id,
                "redirect_uri": self.redirect_uri,
                "scope": self._settings.oidc_scopes,
                "state": state,
                "nonce": nonce,
                "code_challenge": pkce_challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        return f"{discovery['authorization_endpoint']}?{query}"

    async def complete(self, *, code: str, state: str) -> tuple[dict[str, Any], str]:
        """Exchange the code and validate the ID token. Returns ``(claims, return_to)``."""
        key = f"oidc:state:{state}"
        stored = await self._kv.get(key)
        # Single use: the state is deleted whether or not the exchange succeeds.
        await self._kv.delete(key)
        if stored is None:
            raise AuthenticationError("the sign in request expired; please try again")
        pending: dict[str, str] = json.loads(stored)

        discovery = await self._verifier.discovery()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "client_id": self._settings.oidc_client_id,
            "code_verifier": pending["verifier"],
        }
        secret = self._settings.oidc_client_secret.get_secret_value()
        if secret:
            form["client_secret"] = secret
        try:
            response = await self._http.post(discovery["token_endpoint"], data=form, timeout=15)
        except httpx.HTTPError as exc:
            raise ServiceUnavailableError("the identity provider could not be reached") from exc
        if response.status_code != 200:
            log.warning("oidc_code_exchange_rejected", status=response.status_code)
            raise AuthenticationError("the identity provider rejected the sign in")
        id_token = response.json().get("id_token")
        if not isinstance(id_token, str):
            raise AuthenticationError("the identity provider did not return an ID token")

        claims = await self._verifier.verify(id_token, audience=self._settings.oidc_client_id)
        if not constant_time_equals(str(claims.get("nonce", "")), pending["nonce"]):
            raise AuthenticationError("the sign in response could not be verified")
        return claims, pending["return_to"]
