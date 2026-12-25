"""scrypt hashes with parameters stored next to the hash."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

_N, _R, _P = 2**14, 8, 5


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * n * r * 2, dklen=32
    )


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    parts = (salt, _scrypt(password, salt, _N, _R, _P))
    encoded = "$".join(base64.b64encode(part).decode() for part in parts)
    return f"scrypt${_N}${_R}${_P}${encoded}"


def verify_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, expected = stored.split("$")
    actual = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
    return hmac.compare_digest(actual, base64.b64decode(expected))


# Checked when the user does not exist, so both cases take the same time.
DUMMY_HASH = hash_password("no such user")
