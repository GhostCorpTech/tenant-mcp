"""HTTP API of the demo. The browser talks only to this; the MCP endpoint is not public."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from tenant_mcp import __version__
from tenant_mcp.agent.llm import Llm, LlmChain, LlmSettings, ProviderError
from tenant_mcp.agent.loop import AgentResult, Event, McpTools, run_agent
from tenant_mcp.db import Database
from tenant_mcp.demo.access import AccessError, AccessStore, Key
from tenant_mcp.demo.settings import DemoSettings
from tenant_mcp.demo.workspaces import Slot, Tokens, Workspace, Workspaces, crm_state
from tenant_mcp.sample_data import Locale
from tenant_mcp.server.http import endpoint_path

logger = logging.getLogger(__name__)

CLEANUP_EVERY_S = 600
MISSING_ID = 999_999_999
CYRILLIC = re.compile("[а-яё]", re.IGNORECASE)


def language_note(request: str) -> str:
    """Names the language. "The language of the request" once got an answer in Spanish."""
    language = "Russian" if CYRILLIC.search(request) else "English"
    return (
        f" The request is in {language}. Write notes, task titles and the final message in "
        f"{language}, unless the request says otherwise."
    )


type Send = Callable[[str, dict[str, Any]], Awaitable[None]]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OpenBody(Body):
    locale: Locale = "en"


class RunBody(Body):
    request: str = Field(min_length=3)
    toolset: Literal["task", "api"] = "task"
    read_only: bool = False


class CompareBody(Body):
    request: str = Field(min_length=3)


class AnswerBody(Body):
    question: str
    allow: bool


class ReachBody(Body):
    action: Literal["read", "change", "delete"] = "read"


@dataclass(slots=True)
class Question:
    key_id: int
    answer: asyncio.Future[bool]


@dataclass(slots=True)
class Outcome:
    agent: AgentResult = field(default_factory=AgentResult)
    error: str | None = None
    diagnostic_id: str | None = None
    seconds: float = 0


class Demo:
    def __init__(self, settings: DemoSettings) -> None:
        self.settings = settings
        self.demo_db = Database(settings.demo_dsn, max_size=5)
        self.admin_db = Database(settings.admin_dsn, max_size=5)
        self.app_db = Database(settings.app_dsn, max_size=3)
        self.http = httpx2.AsyncClient(timeout=20)
        self.hydra = httpx2.AsyncClient(base_url=settings.hydra_admin_url, timeout=20)
        self.access = AccessStore(
            self.demo_db,
            server_daily_runs=settings.server_daily_runs,
            daily_budget_usd=settings.daily_budget_usd,
        )
        self.tokens = Tokens(self.http, settings.hydra_token_url)
        self.workspaces = Workspaces(
            self.demo_db, self.admin_db, self.hydra, [self.audience(t) for t in ("task", "api")]
        )
        self.llm = LlmChain(*self._models())
        self.questions: dict[str, Question] = {}
        self.busy: set[int] = set()
        self.slots = asyncio.Semaphore(settings.max_parallel_runs)

    def _models(self) -> list[Llm]:
        s = self.settings

        def one(model: str, *, last: bool) -> Llm:
            return Llm(
                LlmSettings(
                    s.llm_base_url,
                    model,
                    s.llm_api_key,
                    max_tokens=2000,
                    # Long silences are common, and a repeat usually helps sooner than the spare
                    # model. A visitor is waiting, so not for as long as in the experiment.
                    timeout_s=75,
                    idle_timeout_s=25,
                    retries=2 if last else 3,
                )
            )

        if s.fallback_model:
            return [one(s.model, last=False), one(s.fallback_model, last=True)]
        return [one(s.model, last=True)]

    def audience(self, toolset: str) -> str:
        return f"{self.settings.mcp_resource}{endpoint_path(toolset)}"

    # --- running the agent -------------------------------------------------------------------

    def tools(
        self, workspace: Workspace, toolset: str, *, read_only: bool, key_id: int, send: Send
    ) -> McpTools:
        async def token() -> str:
            return await self.tokens.get(workspace, self.audience(toolset), read_only=read_only)

        async def emit(event: Event) -> None:
            if event.type != "question":  # sent below, together with its id
                await send(event.type, event.data)

        async def confirm(message: str) -> bool:
            question_id = secrets.token_urlsafe(12)
            question = Question(key_id, asyncio.get_running_loop().create_future())
            self.questions[question_id] = question
            await send("question", {"id": question_id, "message": message})
            try:
                async with asyncio.timeout(self.settings.answer_timeout_s):
                    return await question.answer
            except TimeoutError:
                return False
            finally:
                del self.questions[question_id]

        return McpTools(
            f"{self.settings.mcp_url}{endpoint_path(toolset)}",
            token,
            confirm,
            emit,
            allow_insecure_http=True,  # inside the compose network
        )

    async def run(self, tools: McpTools, request: str) -> Outcome:
        """One request, always accounted for: what was spent is recorded even if it failed."""
        outcome = Outcome()
        started = time.perf_counter()
        try:
            async with asyncio.timeout(self.settings.run_timeout_s):
                await run_agent(
                    self.llm,
                    tools,
                    request,
                    today=dt.date.today(),
                    max_steps=self.settings.max_steps,
                    extra_instructions=language_note(request),
                    result=outcome.agent,
                )
        except ProviderError as exc:
            outcome.error = f"provider_{exc.kind}"
        except TimeoutError:
            outcome.error = "timeout"
        except Exception:
            outcome.error = "internal"
            logger.exception("agent run failed")
        finally:
            outcome.seconds = time.perf_counter() - started
            await asyncio.shield(self.access.add_spending(self.cost(outcome.agent)))
        if outcome.error:
            outcome.diagnostic_id = secrets.token_hex(4)
        logger.info(
            "run id=%s error=%s outcome=%s steps=%d tools=%d tokens=%d/%d seconds=%.1f",
            outcome.diagnostic_id,
            outcome.error,
            outcome.agent.outcome,
            outcome.agent.steps,
            len(outcome.agent.tool_uses),
            outcome.agent.usage.input,
            outcome.agent.usage.output,
            outcome.seconds,
        )
        return outcome

    def cost(self, agent: AgentResult) -> float:
        return sum(
            usage.cost(self.settings.prices[model]) for model, usage in agent.usage_by_model.items()
        )

    def report(self, outcome: Outcome) -> dict[str, Any]:
        agent = outcome.agent
        return {
            "outcome": agent.outcome,
            "message": agent.message,
            "error": outcome.error,
            "diagnostic_id": outcome.diagnostic_id,
            "out_of_steps": agent.out_of_steps,
            "tool_calls": len(agent.tool_uses),
            "seconds": round(outcome.seconds, 1),
            "input_tokens": agent.usage.input,
            "output_tokens": agent.usage.output,
            # Unknown is not zero.
            "cost_usd": None if agent.usage.unreported else round(self.cost(agent), 6),
            "models": sorted(agent.usage_by_model),
        }

    async def cleanup(self) -> None:
        """Free of charge: removes expired companies, never calls a model."""
        while True:
            try:
                if removed := await self.workspaces.remove_expired():
                    logger.info("removed %d expired workspaces", removed)
            except Exception:
                logger.exception("cleanup failed")
            await asyncio.sleep(CLEANUP_EVERY_S)


def changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """What a run did to a company, record by record."""
    names = {
        f"{one}_id": {row["id"]: row[title] for row in after[many]}
        for one, many, title in (("deal", "deals", "title"), ("company", "companies", "name"))
    }

    def about(row: dict[str, Any]) -> str | None:
        """The deal or company a new record belongs to: ten tasks may share one title."""
        return next((found for k, v in names.items() if (found := v.get(row.get(k)))), None)

    out = []
    for table, rows in after.items():
        old = {row["id"]: row for row in before[table]}
        new = {row["id"]: row for row in rows}
        for i, row in new.items():
            if i not in old:
                out.append(
                    {
                        "table": table,
                        "id": i,
                        "action": "created",
                        "record": row,
                        "about": about(row),
                    }
                )
                continue
            fields = {k: v for k, v in row.items() if v != old[i][k] and k not in ("updated_at",)}
            if fields:
                out.append(
                    {"table": table, "id": i, "action": "updated", "record": row, "fields": fields}
                )
        out += [
            {"table": table, "id": i, "action": "deleted", "record": old[i]}
            for i in old.keys() - new.keys()
        ]
    return out


def _json(data: Any, status: int = 200) -> Response:
    return Response(
        json.dumps(data, ensure_ascii=False, default=str),
        status,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


def build_demo(settings: DemoSettings) -> Starlette:
    demo = Demo(settings)

    async def visitor(request: Request) -> Key:
        scheme, _, key = request.headers.get("authorization", "").partition(" ")
        # nginx sets X-Real-IP; this service is not reachable except through it.
        ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "::")
        if scheme.lower() != "bearer":
            raise AccessError("invalid_key", 401)
        return await demo.access.authenticate(key.strip(), ip)

    async def workspace(key: Key, slot: Slot = "main") -> Workspace:
        found = await demo.workspaces.get(key.id, slot)
        if found is None:
            raise AccessError("no_workspace", 409)
        return found

    async def state(space: Workspace) -> dict[str, Any]:
        async with demo.admin_db.connection() as conn:
            data = await crm_state(conn, space.tenant_id)
        # Through JSON once, so that values compare the way the browser sees them.
        plain: dict[str, Any] = json.loads(json.dumps(data, default=_plain))
        return plain

    def stream(key: Key, runs: int, work: Callable[[Send], Awaitable[bool]]) -> StreamingResponse:
        """Server-sent events. If the browser goes away, the work is cancelled."""
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

        async def send(kind: str, data: dict[str, Any]) -> None:
            await queue.put((kind, data))

        async def worker() -> None:
            try:
                async with demo.slots:
                    if not await work(send):
                        await demo.access.refund(key, runs)
                await send("limits", {"remaining": await demo.access.remaining(key)})
            except Exception:
                logger.exception("stream failed")
                await send("failed", {"error": "internal"})
            finally:
                demo.busy.discard(key.id)
                await queue.put(None)

        async def body() -> AsyncIterator[str]:
            task = asyncio.create_task(worker())
            try:
                while True:
                    try:
                        async with asyncio.timeout(15):
                            item = await queue.get()
                    except TimeoutError:
                        yield ": still working\n\n"
                        continue
                    if item is None:
                        break
                    kind, data = item
                    text = json.dumps({"type": kind, **data}, ensure_ascii=False, default=str)
                    yield f"data: {text}\n\n"
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        return StreamingResponse(
            body(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def begin(key: Key, text: str, runs: int) -> None:
        if len(text) > settings.max_request_chars:
            raise AccessError("too_long", 400)
        if key.id in demo.busy:
            raise AccessError("busy", 409)
        demo.busy.add(key.id)
        try:
            await demo.access.reserve(key, runs)
        except BaseException:
            demo.busy.discard(key.id)
            raise

    # --- routes ------------------------------------------------------------------------------

    async def config(_: Request) -> Response:
        return _json(
            {
                "version": __version__,
                "model": settings.model,
                "max_request_chars": settings.max_request_chars,
                "max_steps": settings.max_steps,
                "key_daily_runs": settings.key_daily_runs,
            }
        )

    async def open_session(request: Request) -> Response:
        key = await visitor(request)
        body = OpenBody.model_validate(await request.json())
        space = await demo.workspaces.open(key.id, "main", body.locale)
        return _json(
            {
                "expires_at": space.expires_at,
                "locale": space.locale,
                "remaining": await demo.access.remaining(key),
                "state": await state(space),
            }
        )

    async def get_state(request: Request) -> Response:
        return _json(await state(await workspace(await visitor(request))))

    async def reset(request: Request) -> Response:
        key = await visitor(request)
        if key.id in demo.busy:
            raise AccessError("busy", 409)
        body = OpenBody.model_validate(await request.json())
        space = await demo.workspaces.renew(key.id, "main", body.locale)
        return _json({"expires_at": space.expires_at, "state": await state(space)})

    async def run(request: Request) -> Response:
        key = await visitor(request)
        body = RunBody.model_validate(await request.json())
        space = await workspace(key)
        await begin(key, body.request, 1)

        async def work(send: Send) -> bool:
            tools = demo.tools(
                space, body.toolset, read_only=body.read_only, key_id=key.id, send=send
            )
            outcome = await demo.run(tools, body.request)
            await send("done", demo.report(outcome))
            return outcome.error is None or not outcome.error.startswith("provider")

        return stream(key, 1, work)

    async def compare(request: Request) -> Response:
        key = await visitor(request)
        body = CompareBody.model_validate(await request.json())
        locale = (await workspace(key)).locale
        await begin(key, body.request, 2)

        async def side(send: Send, slot: Slot, toolset: str) -> Outcome:
            async def tagged(kind: str, data: dict[str, Any]) -> None:
                await send(kind, {"side": slot, **data})

            # Both sides start from the same records; the visitor's own company is not touched.
            space = await demo.workspaces.renew(key.id, slot, locale)
            before = await state(space)
            tools = demo.tools(space, toolset, read_only=False, key_id=key.id, send=tagged)
            outcome = await demo.run(tools, body.request)
            made = changes(before, await state(space))
            await tagged("done", {**demo.report(outcome), "changes": made})
            return outcome

        async def work(send: Send) -> bool:
            both = await asyncio.gather(side(send, "left", "api"), side(send, "right", "task"))
            return not all((o.error or "").startswith("provider") for o in both)

        return stream(key, 2, work)

    async def answer(request: Request) -> Response:
        key = await visitor(request)
        body = AnswerBody.model_validate(await request.json())
        question = demo.questions.get(body.question)
        if question is None or question.key_id != key.id or question.answer.done():
            raise AccessError("no_question", 404)
        question.answer.set_result(body.allow)
        return _json({"ok": True})

    async def audit(request: Request) -> Response:
        space = await workspace(await visitor(request))
        async with demo.app_db.tenant(space.client_id) as (conn, _):
            cur = await conn.execute(
                "SELECT id, at, tool, outcome, details, trace_id, duration_ms "
                "FROM crm.audit_log ORDER BY id DESC LIMIT 200"
            )
            return _json({"entries": await cur.fetchall()})

    async def reach(request: Request) -> Response:
        """Call a tool directly with another company's record id, then ask each line of defence."""
        key = await visitor(request)
        body = ReachBody.model_validate(await request.json())
        space = await workspace(key)
        neighbour = await demo.workspaces.neighbour()
        async with demo.admin_db.connection() as conn:
            cur = await conn.execute(
                "SELECT min(id) AS id FROM crm.deals WHERE tenant_id = %s", (neighbour,)
            )
            foreign = (await cur.fetchone() or {})["id"]
        tool, extra = {
            "read": ("get_deal", {}),
            "change": ("update_deal", {"title": "mine now"}),
            "delete": ("delete_deal", {}),
        }[body.action]

        async def quiet(_: str, __: dict[str, Any]) -> None:
            return None

        tools = demo.tools(space, "api", read_only=False, key_id=key.id, send=quiet)
        answers = {}
        for name, deal in (("foreign", foreign), ("missing", MISSING_ID)):
            text, error = await tools.call(tool, {"deal_id": deal, **extra})
            answers[name] = {"id": deal, "text": text, "error": error}

        async def rows(db: Database, query: str, *params: Any, bound: bool) -> int:
            source = db.tenant(space.client_id) if bound else db.connection()
            async with source as opened:
                conn = opened[0] if isinstance(opened, tuple) else opened
                row = await (await conn.execute(query.encode(), params)).fetchone()
                return int(row["n"]) if row else 0

        by_id = "SELECT count(*) AS n FROM crm.deals WHERE id = %s"
        return _json(
            {
                "tool": tool,
                "answers": answers,
                # crm_admin bypasses row-level security, so these two show the filter alone.
                "exists": await rows(demo.admin_db, by_id, foreign, bound=False),
                "with_filter_only": await rows(
                    demo.admin_db,
                    f"{by_id} AND tenant_id = %s",
                    foreign,
                    space.tenant_id,
                    bound=False,
                ),
                # The server's own role with the filter forgotten.
                "with_rls_only": await rows(demo.app_db, by_id, foreign, bound=True),
            }
        )

    async def health(_: Request) -> Response:
        async with demo.demo_db.connection() as conn:
            await conn.execute("SELECT 1")
        return _json({"status": "ok"})

    async def refused(_: Request, exc: Exception) -> Response:
        assert isinstance(exc, AccessError)
        return _json({"error": exc.code}, exc.status)

    async def invalid(_: Request, exc: Exception) -> Response:
        return _json({"error": "invalid_request"}, 400)

    async def broken(_: Request, exc: Exception) -> Response:
        diagnostic = secrets.token_hex(4)
        logger.error("request failed id=%s", diagnostic, exc_info=exc)
        return _json({"error": "internal", "diagnostic_id": diagnostic}, 500)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with demo.demo_db, demo.admin_db, demo.app_db, demo.http, demo.hydra:
            cleaner = asyncio.create_task(demo.cleanup())
            try:
                yield
            finally:
                cleaner.cancel()
                await demo.llm.close()

    return Starlette(
        routes=[
            Route("/api/config", config),
            Route("/api/session", open_session, methods=["POST"]),
            Route("/api/state", get_state),
            Route("/api/reset", reset, methods=["POST"]),
            Route("/api/runs", run, methods=["POST"]),
            Route("/api/compare", compare, methods=["POST"]),
            Route("/api/answer", answer, methods=["POST"]),
            Route("/api/audit", audit),
            Route("/api/reach", reach, methods=["POST"]),
            Route("/healthz", health),
        ],
        exception_handlers={
            AccessError: refused,
            ValidationError: invalid,
            json.JSONDecodeError: invalid,
            Exception: broken,
        },
        lifespan=lifespan,
    )


def _plain(value: Any) -> Any:
    if isinstance(value, dt.date):
        return value.isoformat()
    return float(value)  # Decimal
