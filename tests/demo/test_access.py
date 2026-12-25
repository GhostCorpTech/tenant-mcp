"""Keys and limits of the demo."""

from __future__ import annotations

import asyncio

import pytest

from tenant_mcp.demo.access import AccessError, AccessStore
from tests.demo.conftest import DemoStack


async def code(awaitable: object) -> str:
    with pytest.raises(AccessError) as caught:
        await awaitable  # type: ignore[misc]
    return caught.value.code


async def test_only_the_hash_is_stored(demo: DemoStack) -> None:
    key = await demo.key()
    async with demo.db.connection() as conn:
        rows = await (await conn.execute("SELECT key_hash FROM demo.keys")).fetchall()
    assert key.startswith("tmcp_")
    assert key not in str(rows)
    assert (await demo.access.authenticate(key, "10.0.0.1")).status == "active"


async def test_revoked_and_expired_keys_are_refused(demo: DemoStack) -> None:
    key = await demo.key()
    found = await demo.access.authenticate(key, "10.0.0.1")
    assert await demo.access.revoke(found.id)
    assert await code(demo.access.authenticate(key, "10.0.0.1")) == "revoked"
    old = await demo.key(days=0)
    assert await code(demo.access.authenticate(old, "10.0.0.1")) == "expired"
    old_id = (await demo.access.all())[-1].id
    assert await demo.access.extend(old_id, 1)
    assert (await demo.access.authenticate(old, "10.0.0.1")).id == old_id


async def test_guessing_locks_out_the_address_and_nobody_else(demo: DemoStack) -> None:
    key = await demo.key()
    for _ in range(10):
        assert await code(demo.access.authenticate("tmcp_guess", "10.0.0.2")) == "invalid_key"
    assert await code(demo.access.authenticate(key, "10.0.0.2")) == "locked_out"
    await demo.access.authenticate(key, "10.0.0.3")


async def test_parallel_requests_cannot_overdraw(demo: DemoStack) -> None:
    key = await demo.access.authenticate(await demo.key(daily_limit=3), "10.0.0.1")
    results = await asyncio.gather(
        *(demo.access.reserve(key) for _ in range(10)), return_exceptions=True
    )
    assert sum(r is None for r in results) == 3
    assert await demo.access.remaining(key) == 0
    await demo.access.refund(key)
    assert await demo.access.remaining(key) == 1


async def test_server_limit_gives_the_run_back_to_the_key(demo: DemoStack) -> None:
    key = await demo.access.authenticate(await demo.key(daily_limit=5), "10.0.0.1")
    small = AccessStore(demo.db, server_daily_runs=1, daily_budget_usd=1)
    await small.reserve(key)
    assert await code(small.reserve(key)) == "server_limit"
    assert await demo.access.remaining(key) == 4


async def test_money_ceiling(demo: DemoStack) -> None:
    key = await demo.access.authenticate(await demo.key(), "10.0.0.1")
    await demo.access.add_spending(0.6)
    await demo.access.reserve(key)
    await demo.access.add_spending(0.6)
    assert await code(demo.access.reserve(key)) == "budget_spent"
