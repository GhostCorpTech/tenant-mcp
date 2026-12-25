"""Tests against the running compose stack: `docker compose up -d --wait`, then STACK=1 pytest."""

from __future__ import annotations

import os
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx2
import pytest

MCP_URL = "http://127.0.0.1:8000/mcp"
HYDRA_URL = "http://127.0.0.1:4444"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if not os.environ.get("STACK"):
        for item in items:
            if "tests/stack" in str(item.path):
                item.add_marker(pytest.mark.skip(reason="needs the compose stack and STACK=1"))


class _Form(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hidden: dict[str, str] = {}
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "input" and values.get("type") == "hidden":
            self.hidden[str(values["name"])] = str(values["value"])

    def handle_data(self, data: str) -> None:
        self.text.append(data)


class Browser:
    """Signs in the way a person would: follows redirects, fills in two forms."""

    def __init__(
        self,
        username: str,
        *,
        password: str | None = None,
        allow: bool = True,
        stop_at: str | None = None,
    ) -> None:
        self.stop_at = stop_at
        self.username = username
        self.password = password or username
        self.allow = allow
        self.pages: list[str] = []

    async def open(self, url: str) -> str | None:
        """Returns the redirect back to the application if it was told to stop there."""
        async with httpx2.AsyncClient(follow_redirects=False, timeout=10) as http:
            response = await http.get(url)
            for _ in range(20):
                if response.is_redirect:
                    target = urljoin(str(response.url), response.headers["location"])
                    if self.stop_at and target.startswith(self.stop_at):
                        return target
                    response = await http.get(target)
                    continue
                form = _Form()
                form.feed(response.text)
                self.pages.append(" ".join(" ".join(form.text).split()))
                if "challenge" not in form.hidden or response.status_code >= 400:
                    return None
                data = dict(form.hidden)
                if "/login" in str(response.url):
                    data |= {"username": self.username, "password": self.password}
                else:
                    data["verdict"] = "allow" if self.allow else "deny"
                response = await http.post(str(response.url), data=data)
        return None
