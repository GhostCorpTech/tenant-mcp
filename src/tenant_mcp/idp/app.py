"""Hydra asks two questions: who is this, and what do they allow the application to do.

It also needs help with registration: Hydra 26.2 answers with `"contacts": null`, and the official
TypeScript SDK, which many MCP clients are built on, refuses that answer. `/register` passes the
request on and leaves the nulls out.

Hydra 26.2 ignores the `resource` parameter that MCP clients send (RFC 8707) and would issue a
token without an audience. The consent step fills the gap: it reads `resource` from the original
request, refuses unknown ones and grants it as the audience.
"""

from __future__ import annotations

import asyncio
import html
import logging
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tenant_mcp.db import Database
from tenant_mcp.idp.passwords import DUMMY_HASH, verify_password

logger = logging.getLogger(__name__)

SCOPE_TEXT = {
    "crm:read": "Read companies, contacts, deals, tasks and notes",
    "crm:write": "Create, change and delete them",
    "offline_access": "Stay connected without signing in again",
}
INTERACTIVE_GRANTS = {"authorization_code", "refresh_token"}
MAX_FAILURES = 5
FAILURE_WINDOW_S = 300

_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>
:root{{color-scheme:light dark;--bg:light-dark(#f5f6f8,#101215);--card:light-dark(#fff,#181b20);
--line:light-dark(#d9dde3,#2c3138);--text:light-dark(#14171c,#e8eaed);
--dim:light-dark(#56606d,#a3abb6);--act:light-dark(#1b4fb8,#8fb2ff);
--act-text:light-dark(#fff,#101215);--bad:light-dark(#a3231b,#ff9a90)}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;
background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif;padding:16px}}
main{{width:100%;max-width:400px;background:var(--card);border:1px solid var(--line);
border-radius:8px;padding:28px}}h1{{font-size:20px;margin:0 0 6px}}p{{margin:0 0 16px;
color:var(--dim)}}label{{display:block;font-size:14px;margin:0 0 14px}}
input[type=text],input[type=password]{{display:block;width:100%;margin-top:4px;padding:9px 10px;
font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:6px}}
button{{font:inherit;padding:9px 16px;border-radius:6px;border:1px solid var(--act);
background:var(--act);color:var(--act-text);cursor:pointer}}
button.no{{background:none;color:var(--text);border-color:var(--line)}}
ul{{padding-left:20px;margin:0 0 20px}}.bad{{color:var(--bad)}}
:focus-visible{{outline:2px solid var(--act);outline-offset:2px}}
</style><main>{body}</main></html>"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        _PAGE.format(title=html.escape(title), body=body),
        status,
        {
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
            "frame-ancestors 'none'; base-uri 'none'",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


@dataclass(frozen=True, slots=True)
class IdpSettings:
    database_url: str
    hydra_admin_url: str
    hydra_public_url: str
    # Audiences a token may be issued for: the MCP endpoints of this installation.
    resources: frozenset[str]


class Hydra:
    """The three admin calls this app needs."""

    def __init__(self, admin_url: str) -> None:
        self.http = httpx2.AsyncClient(base_url=admin_url, timeout=10)

    async def _call(self, method: str, path: str, **options: Any) -> dict[str, Any]:
        response = await self.http.request(method, path, **options)
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        return data

    async def request(self, kind: str, challenge: str) -> dict[str, Any]:
        return await self._call(
            "GET", f"/admin/oauth2/auth/requests/{kind}", params={f"{kind}_challenge": challenge}
        )

    async def answer(self, kind: str, verdict: str, challenge: str, body: dict[str, Any]) -> str:
        data = await self._call(
            "PUT",
            f"/admin/oauth2/auth/requests/{kind}/{verdict}",
            params={f"{kind}_challenge": challenge},
            json=body,
        )
        return str(data["redirect_to"])

    async def allow_audience(self, client_id: str, audience: str) -> None:
        """A refresh is granted only for audiences listed on the client itself."""
        client = await self._call("GET", f"/admin/clients/{client_id}")
        listed = client.get("audience") or []
        if audience not in listed:
            await self._call(
                "PATCH",
                f"/admin/clients/{client_id}",
                json=[{"op": "replace", "path": "/audience", "value": [*listed, audience]}],
            )


class Throttle:
    """Slows down password guessing per user name."""

    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = defaultdict(list)

    def blocked(self, username: str) -> bool:
        cutoff = time.monotonic() - FAILURE_WINDOW_S
        recent = [at for at in self._failures.pop(username, []) if at > cutoff]
        if recent:
            self._failures[username] = recent
        return len(recent) >= MAX_FAILURES

    def failed(self, username: str) -> None:
        self._failures[username].append(time.monotonic())

    def passed(self, username: str) -> None:
        self._failures.pop(username, None)


def build_idp(settings: IdpSettings) -> Starlette:
    db = Database(settings.database_url, max_size=3)
    hydra = Hydra(settings.hydra_admin_url)
    throttle = Throttle()

    async def user(column: str, value: str) -> dict[str, Any] | None:
        query = f"SELECT * FROM idp.users WHERE {column} = %s"  # noqa: S608 - column is ours
        async with db.connection() as conn:
            return await (await conn.execute(query.encode(), (value,))).fetchone()

    def login_page(challenge: str, error: str = "") -> HTMLResponse:
        note = f'<p class="bad" role="alert">{html.escape(error)}</p>' if error else ""
        return page(
            "Sign in",
            f"<h1>Sign in to the CRM</h1><p>An application wants to work with your CRM data.</p>"
            f'{note}<form method="post"><input type="hidden" name="challenge" '
            f'value="{html.escape(challenge)}"><label>User name<input type="text" name="username" '
            f'autocomplete="username" required autofocus></label><label>Password<input '
            f'type="password" name="password" autocomplete="current-password" required></label>'
            f"<button>Sign in</button></form>",
            401 if error else 200,
        )

    async def login(request: Request) -> Response:
        if request.method == "GET":
            challenge = request.query_params.get("login_challenge", "")
            pending = await hydra.request("login", challenge)
            if pending.get("skip"):
                accept = {"subject": pending["subject"]}
                return RedirectResponse(await hydra.answer("login", "accept", challenge, accept))
            return login_page(challenge)
        form = await request.form()
        challenge, username = str(form.get("challenge", "")), str(form.get("username", ""))[:100]
        if throttle.blocked(username):
            return login_page(challenge, "Too many attempts. Try again in a few minutes.")
        found = await user("username", username)
        stored = found["password_hash"] if found else DUMMY_HASH
        password = str(form.get("password", ""))[:200]
        if not await asyncio.to_thread(verify_password, password, stored) or not found:
            throttle.failed(username)
            return login_page(challenge, "Wrong user name or password.")
        throttle.passed(username)
        target = await hydra.answer("login", "accept", challenge, {"subject": found["subject"]})
        return RedirectResponse(target, 303)

    async def consent(request: Request) -> Response:
        if request.method == "GET":
            challenge = request.query_params.get("consent_challenge", "")
        else:
            form = await request.form()
            challenge = str(form.get("challenge", ""))
        pending = await hydra.request("consent", challenge)
        account = await user("subject", pending["subject"])
        requested = parse_qs(urlsplit(pending["request_url"]).query).get("resource", [])
        # Everything below is recomputed on POST: the form carries only the challenge and a verdict.
        allowed = [*(account["scopes"] if account else []), "offline_access"]
        scopes = [scope for scope in pending["requested_scope"] if scope in allowed]
        if account is None or not {*requested} <= settings.resources or len(requested) != 1:
            reason = {
                "error": "invalid_target",
                "error_description": "`resource` must name one MCP endpoint of this server",
            }
            return RedirectResponse(await hydra.answer("consent", "reject", challenge, reason), 303)
        client = pending["client"]
        if request.method == "POST":
            if form.get("verdict") != "allow":
                reason = {"error": "access_denied", "error_description": "The user said no"}
                target = await hydra.answer("consent", "reject", challenge, reason)
                return RedirectResponse(target, 303)
            await hydra.allow_audience(client["client_id"], requested[0])
            grant = {"grant_scope": scopes, "grant_access_token_audience": requested}
            return RedirectResponse(await hydra.answer("consent", "accept", challenge, grant), 303)
        items = "".join(f"<li>{SCOPE_TEXT[s]}</li>" for s in scopes if s in SCOPE_TEXT)
        name = html.escape(client.get("client_name") or "An unnamed application")
        back = html.escape(
            urlsplit(
                parse_qs(urlsplit(pending["request_url"]).query).get("redirect_uri", [""])[0]
            ).netloc
        )
        return page(
            "Allow access",
            f"<h1>Allow access to {html.escape(account['company'])}?</h1>"
            # Anyone can register a client under any name, so the page says where the code goes.
            f"<p>“{name}” will be able to do this as {html.escape(account['username'])}. "
            f"You will return to {back}.</p><ul>{items}</ul>"
            f'<form method="post"><input type="hidden" name="challenge" '
            f'value="{html.escape(challenge)}"><button name="verdict" value="allow">Allow</button> '
            f'<button class="no" name="verdict" value="deny">Deny</button></form>',
        )

    async def register(request: Request) -> Response:
        """Dynamic client registration for applications that act for a person."""
        try:
            wanted = await request.json()
        except ValueError:
            wanted = None
        if not isinstance(wanted, dict):
            return JSONResponse({"error": "invalid_client_metadata"}, 400)
        grants = wanted.get("grant_types") or ["authorization_code"]
        if not set(grants) <= INTERACTIVE_GRANTS:
            reason = "only authorization_code and refresh_token are open for registration"
            body = {"error": "invalid_client_metadata", "error_description": reason}
            return JSONResponse(body, 400)
        url = f"{settings.hydra_public_url.rstrip('/')}/oauth2/register"
        answer = await hydra.http.post(url, json=wanted)
        body = {name: value for name, value in answer.json().items() if value is not None}
        return JSONResponse(body, answer.status_code, {"Cache-Control": "no-store"})

    async def on_error(_: Request, exc: Exception) -> Response:
        logger.warning("authorization server refused: %s", type(exc).__name__)
        return page(
            "Sign-in expired",
            "<h1>This sign-in has expired</h1><p>Start again from the application.</p>",
            400,
        )

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with db, hydra.http:
            yield

    return Starlette(
        routes=[
            Route("/login", login, methods=["GET", "POST"]),
            Route("/consent", consent, methods=["GET", "POST"]),
            Route("/register", register, methods=["POST"]),
            Route("/healthz", lambda _: JSONResponse({"status": "ok"})),
        ],
        exception_handlers={httpx2.HTTPStatusError: on_error},
        lifespan=lifespan,
    )
