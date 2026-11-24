"""Outbound request policy for tools (SSRF and data exfiltration control).

Deny by default: a URL is allowed only when its host matches the allowlist
*and* none of the addresses it resolves to are private, loopback, link local or
otherwise internal, unless that exact host was listed on purpose.

This is defence in depth. The enforcing control in production is network level
egress policy (Kubernetes NetworkPolicy, security groups, an egress proxy).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit

from agentic_core.errors import EgressDeniedError

Resolver = Callable[[str, int], Awaitable[list[str]]]


async def _system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _is_internal(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


class EgressPolicy:
    def __init__(self, allowlist: Sequence[str], *, resolver: Resolver | None = None) -> None:
        self._exact = {entry.lower() for entry in allowlist if not entry.startswith("*.")}
        self._suffixes = tuple(entry[1:].lower() for entry in allowlist if entry.startswith("*."))
        self._resolver = resolver or _system_resolver

    def host_allowed(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return host in self._exact or any(host.endswith(suffix) for suffix in self._suffixes)

    async def check(self, url: str) -> None:
        """Raise :class:`EgressDeniedError` unless ``url`` may be requested."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise EgressDeniedError(f"scheme {parts.scheme!r} is not allowed")
        if parts.username or parts.password:
            raise EgressDeniedError("credentials in URLs are not allowed")
        host = (parts.hostname or "").lower()
        if not host or not self.host_allowed(host):
            raise EgressDeniedError(f"host {host!r} is not on the egress allowlist")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            addresses = [host] if _is_ip_literal(host) else await self._resolver(host, port)
        except OSError as exc:
            raise EgressDeniedError(f"host {host!r} could not be resolved") from exc
        # A wildcard match must never reach an internal address; an exact entry may
        # (operators can deliberately allow "internal-api.corp" or "10.0.0.5").
        if host not in self._exact and any(_is_internal(address) for address in addresses):
            raise EgressDeniedError(f"host {host!r} resolves to an internal address")


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
