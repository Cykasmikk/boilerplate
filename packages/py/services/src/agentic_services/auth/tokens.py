"""JWT validation.

Two verifiers implement :class:`TokenVerifier`:

* :class:`JwksVerifier` validates tokens from any OpenID Connect provider
  using its published JWKS (fetched through discovery and cached).
* :class:`DevIssuer` is a built in issuer for local development and tests, so
  the platform runs with zero external accounts. It is never constructed when
  ``AUTH_MODE=oidc``.

Both pin the accepted algorithms to asymmetric ones. ``alg: none`` and HMAC
algorithms are always rejected, which rules out key confusion attacks.
"""

from __future__ import annotations

import time
from typing import Any, Protocol

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from agentic_core.errors import AuthenticationError, ServiceUnavailableError
from agentic_core.ids import uuid7
from agentic_core.logging import get_logger

log = get_logger(__name__)

ALLOWED_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384")
_LEEWAY_SECONDS = 30
_REQUIRED_CLAIMS = ["exp", "iat", "sub"]


class TokenVerifier(Protocol):
    async def verify(self, token: str, *, audience: str | None = None) -> dict[str, Any]:
        """Return the validated claims or raise :class:`AuthenticationError`."""
        ...


def _decode(
    token: str, key: Any, *, algorithm: str, issuer: str, audience: str | None
) -> dict[str, Any]:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            key,
            algorithms=[algorithm],
            issuer=issuer,
            audience=audience,
            leeway=_LEEWAY_SECONDS,
            options={"require": _REQUIRED_CLAIMS, "verify_aud": audience is not None},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("the access token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError("the access token is not valid") from exc
    return claims


def _header(token: str) -> dict[str, Any]:
    try:
        header: dict[str, Any] = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError("the access token is not valid") from exc
    if header.get("alg") not in ALLOWED_ALGORITHMS:
        raise AuthenticationError("the access token uses an unsupported algorithm")
    return header


class DevIssuer:
    """Signs and verifies RS256 tokens with a local key. Development only."""

    def __init__(self, issuer: str, private_key_pem: str = "", audience: str = "agentic") -> None:
        self.issuer = issuer.rstrip("/")
        self.audience = audience
        if private_key_pem:
            loaded = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
            if not isinstance(loaded, rsa.RSAPrivateKey):
                raise ValueError("AUTH_DEV_PRIVATE_KEY must be an RSA private key")
            self._key = loaded
        else:
            self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._kid = f"dev-{uuid7().hex[:12]}"

    def issue(
        self,
        *,
        subject: str,
        email: str,
        name: str = "",
        tenant: str | None = None,
        ttl_seconds: int = 3600,
        extra_claims: dict[str, Any] | None = None,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.audience,
            "sub": subject,
            "email": email,
            # The dev issuer only signs for accounts it already knows (password
            # login or test fixtures), so it vouches for the address.
            "email_verified": True,
            "name": name,
            "iat": now,
            "exp": now + ttl_seconds,
            "jti": uuid7().hex,
        }
        if tenant:
            claims["tenant"] = tenant
        claims.update(extra_claims or {})
        return jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self._kid})

    def jwks(self) -> dict[str, Any]:
        jwk: dict[str, Any] = RSAAlgorithm.to_jwk(self._key.public_key(), as_dict=True)
        return {"keys": [{**jwk, "kid": self._kid, "use": "sig", "alg": "RS256"}]}

    async def verify(self, token: str, *, audience: str | None = None) -> dict[str, Any]:
        header = _header(token)
        if header.get("kid") != self._kid:
            raise AuthenticationError("the access token was signed by an unknown key")
        return _decode(
            token,
            self._key.public_key(),
            algorithm=str(header["alg"]),
            issuer=self.issuer,
            audience=audience or self.audience,
        )


class JwksVerifier:
    """Validates tokens against an OIDC provider's JWKS.

    Keys are cached for ``cache_ttl`` seconds. An unknown ``kid`` triggers one
    refresh (providers rotate keys), rate limited by ``min_refresh_interval`` so
    forged tokens cannot be used to hammer the provider.
    """

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        http: httpx.AsyncClient,
        jwks_uri: str | None = None,
        cache_ttl: float = 3600.0,
        min_refresh_interval: float = 30.0,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.audience = audience
        self._http = http
        self._jwks_uri = jwks_uri
        self._cache_ttl = cache_ttl
        self._min_refresh_interval = min_refresh_interval
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = 0.0
        self._discovery: dict[str, Any] | None = None

    async def discovery(self) -> dict[str, Any]:
        if self._discovery is None:
            document = await self._get_json(f"{self.issuer}/.well-known/openid-configuration")
            if str(document.get("issuer", "")).rstrip("/") != self.issuer:
                raise ServiceUnavailableError("the identity provider's issuer does not match")
            self._discovery = document
        return self._discovery

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = await self._http.get(url, timeout=10)
            response.raise_for_status()
            body: dict[str, Any] = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.error("oidc_fetch_failed", url=url, error=type(exc).__name__)
            raise ServiceUnavailableError("the identity provider could not be reached") from exc
        return body

    async def _refresh(self) -> None:
        uri = self._jwks_uri or str((await self.discovery())["jwks_uri"])
        document = await self._get_json(uri)
        keys: dict[str, jwt.PyJWK] = {}
        for raw in document.get("keys", []):
            if raw.get("use", "sig") != "sig" or "kid" not in raw:
                continue
            try:
                keys[raw["kid"]] = jwt.PyJWK(raw)
            except jwt.PyJWTError:
                continue  # an algorithm this deployment does not support
        self._keys = keys
        self._fetched_at = time.monotonic()

    async def _key(self, kid: str) -> jwt.PyJWK:
        age = time.monotonic() - self._fetched_at
        if (
            not self._keys
            or age > self._cache_ttl
            or (kid not in self._keys and age > self._min_refresh_interval)
        ):
            await self._refresh()
        key = self._keys.get(kid)
        if key is None:
            raise AuthenticationError("the access token was signed by an unknown key")
        return key

    async def verify(self, token: str, *, audience: str | None = None) -> dict[str, Any]:
        header = _header(token)
        key = await self._key(str(header.get("kid", "")))
        return _decode(
            token,
            key.key,
            algorithm=str(header["alg"]),
            issuer=self.issuer,
            audience=audience or self.audience,
        )
