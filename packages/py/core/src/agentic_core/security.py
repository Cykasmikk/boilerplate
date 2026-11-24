"""Security primitives: password hashing, secret tokens, keyed hashes.

* Passwords (dev issuer only) use Argon2id via ``argon2-cffi`` defaults.
* API keys and session IDs are high entropy random values, so they are stored
  as HMAC-SHA256 digests keyed with ``SECRET_KEY`` (fast, constant time lookup
  by digest, useless to an attacker who only has the database).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

_hasher = PasswordHasher()
API_KEY_PREFIX = "ak"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        # Burn comparable time so the response does not reveal that the user has no password.
        _hasher.hash(password)
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (Argon2Error, InvalidHashError):
        return False


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def keyed_hash(value: str, key: str) -> str:
    return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def generate_api_key() -> tuple[str, str]:
    """Return ``(full_key, prefix)``. Only the prefix and a hash are ever stored."""
    prefix = secrets.token_hex(4)
    return f"{API_KEY_PREFIX}_{prefix}_{secrets.token_urlsafe(32)}", prefix


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
