"""The full path of an unknown client: discovery, registration, sign-in, consent, tools."""

from __future__ import annotations

import secrets
from base64 import urlsafe_b64encode
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import jwt
import pytest
from mcp import Client
from mcp.client.oauth import BrowserAuth, OAuthError

from tests.stack.conftest import HYDRA_URL, MCP_URL, Browser


def client(browser: Browser, **options: Any) -> Client:
    auth = BrowserAuth("Stack test", open_url=browser.open, **options)
    return Client(MCP_URL, auth=auth)


def _all_messages(error: BaseException) -> str:
    inner = error.exceptions if isinstance(error, BaseExceptionGroup) else ()
    return " ".join([str(error), *map(_all_messages, inner)])


async def test_a_new_client_signs_in_and_works() -> None:
    browser = Browser("alice")
    async with client(browser) as mcp:
        assert mcp.protocol_version == "2026-07-28"
        found = await mcp.call_tool("find_customer", {"query": "smith"})
    assert found.structured_content is not None
    assert len(found.structured_content["contacts"]) == 2
    consent = browser.pages[1]
    assert "Allow access to Acme?" in consent
    assert "“Stack test” will be able to do this as alice" in consent
    assert "You will return to 127.0.0.1" in consent
    assert "Create, change and delete them" in consent


async def test_people_of_different_companies_see_different_records() -> None:
    ids = []
    for name in ("alice", "bob"):
        async with client(Browser(name)) as mcp:
            deals = (await mcp.call_tool("search_deals", {})).structured_content
            assert deals is not None
            ids.append({deal["id"] for deal in deals["deals"]})
    assert ids[0]
    assert ids[1]
    assert not ids[0] & ids[1]


async def test_a_reader_cannot_grant_more_than_they_have() -> None:
    browser = Browser("victor")
    async with client(browser) as mcp:
        assert not (await mcp.call_tool("search_deals", {})).is_error
    assert "Create, change" not in browser.pages[1]
    # The client asks for the missing permission once more and still does not get it.
    with pytest.raises(BaseException) as caught:  # noqa: PT011 - wrapped in a group
        async with client(Browser("victor")) as mcp:
            await mcp.call_tool("save_customer", {"company": {"name": "x"}})
    assert "did not grant the scopes" in _all_messages(caught.value)


@pytest.mark.parametrize(
    "browser", [Browser("alice", allow=False), Browser("alice", password="wrong")]
)
async def test_no_consent_or_wrong_password_means_no_access(browser: Browser) -> None:
    async def give_up(url: str) -> None:
        await browser.open(url)
        if browser.password == "wrong":
            raise OAuthError("the person gave up")

    with pytest.raises(BaseException):  # noqa: B017, PT011
        async with Client(MCP_URL, auth=BrowserAuth("Stack test", open_url=give_up)) as mcp:
            await mcp.list_tools()


async def _raw_flow(resource: str) -> tuple[httpx2.Response, str]:
    """Authorization code flow by hand, to look at the tokens."""
    callback = "http://127.0.0.1:9/callback"
    verifier = secrets.token_urlsafe(48)
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    async with httpx2.AsyncClient() as http:
        registration = {
            "client_name": "Raw",
            "redirect_uris": [callback],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": "crm:read offline_access",
        }
        client_id = (await http.post(f"{HYDRA_URL}/oauth2/register", json=registration)).json()[
            "client_id"
        ]
        query = {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": callback,
            "scope": "crm:read offline_access",
            "state": secrets.token_urlsafe(16),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": resource,
        }
        browser = Browser("alice", stop_at=callback)
        back = await browser.open(f"{HYDRA_URL}/oauth2/auth?{urlencode(query)}")
        assert back is not None
        answer = parse_qs(urlsplit(back).query)
        if "error" in answer:
            return httpx2.Response(400, json=answer), client_id
        form = {
            "grant_type": "authorization_code",
            "code": answer["code"][0],
            "redirect_uri": callback,
            "client_id": client_id,
            "code_verifier": verifier,
        }
        return await http.post(f"{HYDRA_URL}/oauth2/token", data=form), client_id


async def test_refreshed_token_keeps_the_audience() -> None:
    first, client_id = await _raw_flow(MCP_URL)
    form = {
        "grant_type": "refresh_token",
        "refresh_token": first.json()["refresh_token"],
        "client_id": client_id,
    }
    async with httpx2.AsyncClient() as http:
        second = (await http.post(f"{HYDRA_URL}/oauth2/token", data=form)).json()
    claims = jwt.decode(second["access_token"], options={"verify_signature": False})
    assert (claims["aud"], claims["scp"]) == ([MCP_URL], ["crm:read", "offline_access"])


async def test_consent_refuses_a_resource_that_is_not_ours() -> None:
    refused, _ = await _raw_flow("http://another-service.test/mcp")
    assert refused.json()["error"] == ["invalid_target"]


async def test_registration_answer_has_no_nulls() -> None:
    """The official TypeScript SDK refuses `"contacts": null`, which Hydra sends."""
    wanted = {
        "client_name": "Nulls",
        "redirect_uris": ["http://127.0.0.1/callback"],
        "token_endpoint_auth_method": "none",
    }
    async with httpx2.AsyncClient() as http:
        metadata = (await http.get(f"{HYDRA_URL}/.well-known/oauth-authorization-server")).json()
        ours = await http.post(metadata["registration_endpoint"], json=wanted)
        bare = await http.post(f"{HYDRA_URL}/oauth2/register", json=wanted)
        machine = {**wanted, "grant_types": ["client_credentials"]}
        refused = await http.post(metadata["registration_endpoint"], json=machine)
    assert ours.status_code == 201
    assert ours.json()["client_id"]
    assert None not in ours.json().values()
    assert bare.json()["contacts"] is None  # when Hydra stops doing this, `/register` can go
    assert refused.status_code == 400


async def test_hydra_alone_would_issue_a_token_without_an_audience() -> None:
    """Why the consent step sets it. If Hydra learns RFC 8707, this test says so."""
    async with httpx2.AsyncClient() as http:
        registered = (
            await http.post(
                f"{HYDRA_URL}/oauth2/register",
                json={
                    "grant_types": ["client_credentials"],
                    "scope": "crm:read crm:write",
                    "token_endpoint_auth_method": "client_secret_post",
                },
            )
        ).json()
        token = (
            await http.post(
                f"{HYDRA_URL}/oauth2/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                    "scope": "crm:read",
                    "resource": MCP_URL,
                },
            )
        ).json()["access_token"]
        # The registered stranger holds a validly signed token, and it opens nothing.
        response = await http.post(MCP_URL, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
