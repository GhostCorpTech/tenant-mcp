"""What the server accepts as an access token, and how it refuses the rest."""

from __future__ import annotations

import time
from typing import Any

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import Client
from mcp.client.oauth import BearerAuth
from mcp.types import ElicitResult, InputRequiredResult

from tenant_mcp.db import Database
from tests.conftest import SeededTenant
from tests.http.conftest import Replica
from tests.server.test_requests import audit

ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


async def post(
    replica: Replica, token: str | None, tool: str = "search_deals", **headers: str
) -> httpx2.Response:
    """A raw tools/call, to see status codes and headers."""
    arguments = {"deal_ids": [1], "amount": 1} if tool == "update_deals" else {}
    sent = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/call",
        "Mcp-Name": tool,
        **({"Authorization": f"Bearer {token}"} if token else {}),
        **headers,
    }
    async with httpx2.AsyncClient() as http:
        return await http.post(
            replica.url,
            headers=sent,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments, "_meta": ENVELOPE},
            },
        )


async def test_a_good_token_works(replica: Replica, acme: SeededTenant) -> None:
    response = await post(replica, replica.issuer.token(acme.subject))
    assert response.status_code == 200
    assert response.json()["result"]["structuredContent"]["total"] > 0


async def test_no_token_points_to_the_metadata(replica: Replica) -> None:
    response = await post(replica, None)
    assert response.status_code == 401
    where = f"{replica.base}/.well-known/oauth-protected-resource/mcp"
    assert f'resource_metadata="{where}"' in response.headers["www-authenticate"]
    async with httpx2.AsyncClient() as http:
        metadata = (await http.get(where)).json()
    assert metadata["resource"] == replica.url
    assert metadata["scopes_supported"] == ["crm:read", "crm:write"]


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": ["http://another-service.test/mcp"]},
        {"aud": []},
        {"aud": None},
        {"iss": "http://evil.test/"},
        {"exp": int(time.time()) - 60},
        {"exp": None},
        {"sub": None},
        # An ID token: same key and issuer, no scopes and no client_id.
        {"scp": None, "client_id": None},
    ],
    ids=[
        "other audience",
        "empty audience",
        "no audience",
        "other issuer",
        "expired",
        "no expiry",
        "no subject",
        "id token",
    ],
)
async def test_wrong_claims_are_refused(
    replica: Replica, acme: SeededTenant, claims: dict[str, Any]
) -> None:
    response = await post(replica, replica.issuer.token(acme.subject, **claims))
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


async def test_forged_signatures_are_refused(replica: Replica, acme: SeededTenant) -> None:
    good = replica.issuer.token(acme.subject)
    claims = jwt.decode(good, options={"verify_signature": False})
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = [
        replica.issuer.token(acme.subject, key=stranger),
        jwt.encode(claims, "", algorithm="none", headers={"kid": "k1"}),
        # Algorithm confusion: an HMAC with a guessable secret.
        jwt.encode(claims, "k" * 32, algorithm="HS256", headers={"kid": "k1"}),
        good[:-6] + "AAAAAA",
        "not-a-token",
    ]
    for token in forged:
        assert (await post(replica, token)).status_code == 401


async def test_key_rotation_is_picked_up_without_a_restart(
    replica: Replica, acme: SeededTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tenant_mcp.server.auth.JWKS_MIN_REFETCH_S", 0)
    replica.issuer.add_key("k2")
    assert (await post(replica, replica.issuer.token(acme.subject, kid="k2"))).status_code == 200


async def test_unknown_key_ids_do_not_flood_the_authorization_server(
    replica: Replica, acme: SeededTenant
) -> None:
    await post(replica, replica.issuer.token(acme.subject))
    before = replica.issuer.fetches
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for i in range(20):
        await post(replica, replica.issuer.token(acme.subject, kid=f"made-up-{i}", key=stranger))
    assert replica.issuer.fetches - before <= 1


async def test_missing_permission_is_an_http_challenge(
    replica: Replica, app_db: Database, acme: SeededTenant
) -> None:
    reader = replica.issuer.token(acme.subject, scp=["crm:read"])
    assert (await post(replica, reader)).status_code == 200
    response = await post(replica, reader, tool="update_deals")
    assert response.status_code == 403
    challenge = response.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in challenge
    assert 'scope="crm:read crm:write"' in challenge
    last = (await audit(app_db, acme))[-1]
    assert (last["tool"], last["outcome"]) == ("update_deals", "insufficient_scope")


async def test_a_harmless_name_in_the_header_does_not_smuggle_a_write(
    replica: Replica, acme: SeededTenant
) -> None:
    reader = replica.issuer.token(acme.subject, scp=["crm:read"])
    response = await post(replica, reader, tool="update_deals", **{"Mcp-Name": "search_deals"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32020


async def test_confirmation_state_belongs_to_one_person(
    replica: Replica, admin_db: Database, acme: SeededTenant
) -> None:
    """Two people of the same company, the same client: one cannot use the other's question."""
    async with admin_db.connection() as conn:
        await conn.execute(
            "INSERT INTO crm.members (subject, tenant_id) VALUES (%s, %s)",
            (f"second-{acme.id}", acme.id),
        )

    async def yes(*_: Any) -> ElicitResult:
        return ElicitResult(action="accept", content={"confirm": True})

    def connect(subject: str) -> Client:
        auth = BearerAuth(replica.issuer.token(subject))
        return Client(replica.url, auth=auth, elicitation_callback=yes)

    async with connect(acme.subject) as first:
        found = await first.call_tool("search_deals", {})
        assert found.structured_content is not None
        arguments = {"kind": "deal", "ids": [found.structured_content["deals"][0]["id"]]}
        question = await first.session.call_tool(
            "delete_records", arguments, allow_input_required=True
        )
    assert isinstance(question, InputRequiredResult)
    async with connect(f"second-{acme.id}") as second:
        with pytest.raises(ExceptionGroup, match="unhandled") as caught:
            async with connect(f"second-{acme.id}") as other:
                await other.session.call_tool(
                    "delete_records",
                    arguments,
                    input_responses={
                        "confirm": ElicitResult(action="accept", content={"confirm": True})
                    },
                    request_state=question.request_state,
                    allow_input_required=True,
                )
        assert "requestState" in repr(caught.value)
        still = await second.call_tool("search_deals", {})
        assert still.structured_content == found.structured_content


async def test_wrong_host_and_large_bodies_are_refused(
    replica: Replica, acme: SeededTenant
) -> None:
    token = replica.issuer.token(acme.subject)
    assert (await post(replica, token, Host="evil.test")).status_code == 421
    async with httpx2.AsyncClient() as http:
        response = await http.post(
            replica.url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            content=b"x" * 70_000,
        )
    assert response.status_code == 413


async def test_health(replica: Replica) -> None:
    async with httpx2.AsyncClient() as http:
        assert (await http.get(f"{replica.base}/healthz")).json() == {"status": "ok"}
        assert (await http.get(f"{replica.base}/nothing")).status_code == 404
