"""Settings from environment variables. Secrets are never printed."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit


class ConfigError(Exception):
    pass


def _need(env: Mapping[str, str], name: str) -> str:
    if value := env.get(name, "").strip():
        return value
    raise ConfigError(f"{name} is not set")


@dataclass(frozen=True, slots=True)
class ServerSettings:
    database_url: str = field(repr=False)
    public_url: str
    issuer: str
    jwks_url: str
    # The first key encrypts, all of them decrypt: add the new key second, then swap.
    state_keys: tuple[str, ...] = field(repr=False)
    pool_size: int = 10
    rate_per_second: float = 20
    rate_burst: float = 40
    toolsets: tuple[str, ...] = ("task",)
    host: str = "0.0.0.0"  # noqa: S104 - inside a container, published only by nginx
    port: int = 8000

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_url).netloc

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> ServerSettings:
        issuer = _need(env, "OAUTH_ISSUER")
        keys = tuple(k.strip() for k in _need(env, "REQUEST_STATE_KEYS").split(",") if k.strip())
        if any(len(key) < 32 for key in keys):
            raise ConfigError("every key in REQUEST_STATE_KEYS needs at least 32 characters")
        return cls(
            database_url=_need(env, "DATABASE_URL"),
            public_url=_need(env, "MCP_PUBLIC_URL").rstrip("/"),
            issuer=issuer,
            jwks_url=env.get("OAUTH_JWKS_URL") or f"{issuer.rstrip('/')}/.well-known/jwks.json",
            state_keys=keys,
            pool_size=int(env.get("DB_POOL_SIZE", "10")),
            rate_per_second=float(env.get("RATE_PER_SECOND", "20")),
            rate_burst=float(env.get("RATE_BURST", "40")),
            toolsets=tuple(env.get("TOOLSETS", "task").split(",")),
            port=int(env.get("PORT", "8000")),
        )
