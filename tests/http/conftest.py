"""One replica over real HTTP. The test plays the authorization server: it owns the keys."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from tenant_mcp.config import ServerSettings
from tenant_mcp.server.http import build_app

ISSUER = "http://issuer.test/"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@asynccontextmanager
async def serve(app: Any, port: int) -> AsyncIterator[None]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - uvicorn has no event for this
        await asyncio.sleep(0.02)
    yield
    server.should_exit = True
    await task


@dataclass
class Issuer:
    """Signs whatever a test asks for."""

    resource: str
    keys: dict[str, rsa.RSAPrivateKey] = field(default_factory=dict)
    fetches: int = 0

    def add_key(self, kid: str) -> None:
        self.keys[kid] = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def token(self, subject: str, *, kid: str = "k1", key: Any = None, **claims: Any) -> str:
        now = int(time.time())
        body = {
            "iss": ISSUER,
            "aud": [self.resource],
            "sub": subject,
            "client_id": "test-app",
            "scp": ["crm:read", "crm:write"],
            "iat": now,
            "exp": now + 600,
            **claims,
        }
        body = {name: value for name, value in body.items() if value is not None}
        return jwt.encode(body, key or self.keys[kid], algorithm="RS256", headers={"kid": kid})

    def jwks(self) -> dict[str, Any]:
        self.fetches += 1
        return {
            "keys": [
                {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(k.public_key())), "kid": kid}
                for kid, k in self.keys.items()
            ]
        }


@dataclass(frozen=True)
class Replica:
    base: str
    issuer: Issuer

    @property
    def url(self) -> str:
        return f"{self.base}/mcp"


@pytest.fixture(scope="session")
async def replica(app_dsn: str) -> AsyncIterator[Replica]:
    port, jwks_port = free_port(), free_port()
    base = f"http://127.0.0.1:{port}"
    issuer = Issuer(resource=f"{base}/mcp")
    issuer.add_key("k1")

    async def jwks(_: Any) -> JSONResponse:
        return JSONResponse(issuer.jwks())

    settings = ServerSettings(
        database_url=app_dsn,
        public_url=base,
        issuer=ISSUER,
        jwks_url=f"http://127.0.0.1:{jwks_port}/jwks",
        state_keys=("s" * 32,),
        pool_size=5,
    )
    async with (
        serve(Starlette(routes=[Route("/jwks", jwks)]), jwks_port),
        serve(build_app(settings), port),
    ):
        yield Replica(base, issuer)
