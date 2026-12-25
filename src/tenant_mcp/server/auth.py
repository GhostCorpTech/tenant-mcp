"""Access token checks. The server issues nothing and passes the token on to nobody."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken, TokenVerifier
from starlette.types import ASGIApp, Receive, Scope, Send

from tenant_mcp.server.requests import Principal
from tenant_mcp.server.tools import AnyTool

logger = logging.getLogger(__name__)

ALGORITHMS = ["RS256", "ES256"]
JWKS_MAX_AGE_S = 3600
# An unknown key id triggers a refetch, but not more often than this.
JWKS_MIN_REFETCH_S = 10


class SigningKeys:
    """The authorization server's public keys, cached and refreshed on rotation."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = float("-inf")
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> jwt.PyJWK | None:
        age = time.monotonic() - self._fetched_at
        if (kid not in self._keys and age > JWKS_MIN_REFETCH_S) or age > JWKS_MAX_AGE_S:
            async with self._lock:
                if time.monotonic() - self._fetched_at >= min(age, JWKS_MIN_REFETCH_S):
                    await self._fetch()
        return self._keys.get(kid)

    async def _fetch(self) -> None:
        try:
            async with httpx2.AsyncClient(timeout=5) as http:
                response = await http.get(self._url)
                response.raise_for_status()
                self._keys = {
                    key.key_id: key
                    for key in jwt.PyJWKSet.from_dict(response.json()).keys
                    if key.key_id
                }
        except (httpx2.HTTPError, ValueError, jwt.PyJWTError):
            # Keep serving with the keys we have; retry after the minimum interval.
            logger.exception("cannot fetch signing keys")
        self._fetched_at = time.monotonic()


class JwtVerifier(TokenVerifier):
    """Signature, algorithm, issuer, expiry, audience and shape of an access token."""

    def __init__(self, keys: SigningKeys, *, issuer: str, resource: str) -> None:
        self._keys = keys
        self._issuer = issuer
        self._resource = resource

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            key = await self._keys.get(kid) if isinstance(kid, str) else None
            if key is None:
                return None
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                issuer=self._issuer,
                # A token for another service, or for nobody in particular, is not for us.
                audience=self._resource,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            logger.info("token refused: %s", type(exc).__name__)
            return None
        client_id, scopes = claims.get("client_id"), claims.get("scp")
        # ID tokens are signed with the same keys; they carry neither of these.
        if not isinstance(client_id, str) or not isinstance(scopes, list):
            return None
        return AccessToken(
            token="",  # nothing downstream needs it, so nothing downstream can leak it
            client_id=client_id,
            scopes=[str(scope) for scope in scopes],
            expires_at=int(claims["exp"]),
            resource=self._resource,
            subject=str(claims["sub"]),
            claims={"iss": claims["iss"]},
        )


def principal_from_token() -> Principal:
    token = get_access_token()
    if token is None or token.subject is None:
        raise PermissionError("no verified access token")
    return Principal(token.subject, token.client_id, frozenset(token.scopes))


class ToolScopeMiddleware:
    """Answers 403 insufficient_scope when a token lacks the permission a tool needs.

    The specification asks for an HTTP challenge, so that a client can request the missing scope
    from the user. The tool name comes from the `Mcp-Name` header: the transport rejects a request
    whose header differs from the body. The check in the call handler remains for old clients,
    which do not send the header.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        path: str,
        tools: dict[str, AnyTool],
        metadata_url: str,
        on_denied: Callable[[Principal, AnyTool], Awaitable[None]],
    ) -> None:
        self._app = app
        self._path = path
        self._tools = tools
        self._metadata_url = metadata_url
        self._on_denied = on_denied

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        user = scope.get("user")
        if scope["type"] != "http" or scope["path"] != self._path:
            return await self._app(scope, receive, send)
        if not isinstance(user, AuthenticatedUser):
            return await self._app(scope, receive, send)
        headers = dict(scope["headers"])
        tool = None
        if headers.get(b"mcp-method") == b"tools/call":
            tool = self._tools.get(headers.get(b"mcp-name", b"").decode("latin-1"))
        if tool is None or tool.scope in user.scopes:
            return await self._app(scope, receive, send)

        token = user.access_token
        await self._on_denied(
            Principal(token.subject or "", token.client_id, frozenset(token.scopes)), tool
        )
        wanted = " ".join(sorted({*user.scopes, tool.scope}))
        reason = f"{tool.name} needs {tool.scope}"
        challenge = (
            f'Bearer error="insufficient_scope", scope="{wanted}", '
            f'resource_metadata="{self._metadata_url}", error_description="{reason}"'
        )
        body = json.dumps({"error": "insufficient_scope", "error_description": reason}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", challenge.encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
