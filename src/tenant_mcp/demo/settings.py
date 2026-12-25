"""Demo settings. Every limit has a safe default; secrets and addresses have none."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from tenant_mcp.agent.llm import Price
from tenant_mcp.config import ConfigError, _need


@dataclass(frozen=True, slots=True)
class DemoSettings:
    # demo_app: keys and workspaces; crm_admin: provisioning; crm_app: what the MCP server sees.
    demo_dsn: str = field(repr=False)
    admin_dsn: str = field(repr=False)
    app_dsn: str = field(repr=False)
    # Where to connect, and the public name tokens are issued for.
    mcp_url: str
    mcp_resource: str
    hydra_admin_url: str
    hydra_token_url: str
    llm_base_url: str = field(repr=False)
    llm_api_key: str = field(repr=False)
    model: str
    fallback_model: str | None
    prices: dict[str, Price]
    public_url: str = ""
    key_days: int = 30
    key_daily_runs: int = 20
    server_daily_runs: int = 200
    daily_budget_usd: float = 1.0
    max_parallel_runs: int = 4
    max_request_chars: int = 500
    max_steps: int = 12
    run_timeout_s: float = 240
    answer_timeout_s: float = 120

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> DemoSettings:
        model, fallback = _need(env, "LLM_MODEL"), env.get("LLM_FALLBACK_MODEL") or None
        prices = {m: Price(**p) for m, p in json.loads(_need(env, "LLM_PRICES_USD")).items()}
        # Without a price the money ceiling would silently stop working.
        if missing := {m for m in (model, fallback) if m} - prices.keys():
            raise ConfigError(f"LLM_PRICES_USD has no price for {', '.join(sorted(missing))}")
        return cls(
            demo_dsn=_need(env, "DEMO_DATABASE_URL"),
            admin_dsn=_need(env, "CRM_ADMIN_DATABASE_URL"),
            app_dsn=_need(env, "CRM_APP_DATABASE_URL"),
            mcp_url=_need(env, "MCP_URL").rstrip("/"),
            mcp_resource=_need(env, "MCP_PUBLIC_URL").rstrip("/"),
            hydra_admin_url=_need(env, "HYDRA_ADMIN_URL"),
            hydra_token_url=_need(env, "HYDRA_TOKEN_URL"),
            llm_base_url=_need(env, "LLM_BASE_URL"),
            llm_api_key=_need(env, "LLM_API_KEY"),
            model=model,
            fallback_model=fallback,
            prices=prices,
            public_url=env.get("DEMO_PUBLIC_URL", "").rstrip("/"),
            key_days=int(env.get("DEMO_KEY_DAYS", "30")),
            key_daily_runs=int(env.get("DEMO_KEY_DAILY_RUNS", "20")),
            server_daily_runs=int(env.get("DEMO_SERVER_DAILY_RUNS", "200")),
            daily_budget_usd=float(env.get("DEMO_DAILY_BUDGET_USD", "1")),
        )
