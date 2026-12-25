"""An OpenAI-compatible endpoint that plays a script."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

type Turn = Callable[[list[dict[str, Any]]], dict[str, Any]]


def use(name: str, **arguments: Any) -> dict[str, Any]:
    call = {"id": "c1", "function": {"name": name, "arguments": json.dumps(arguments)}}
    return {"tool_calls": [{"index": 0, **call}]}


def finish(message: str = "Done.", outcome: str = "done") -> dict[str, Any]:
    return use("finish", outcome=outcome, message=message)


@dataclass
class Model:
    """Plays a list of turns. A turn may look at the conversation, as a model would."""

    turns: list[Turn | dict[str, Any] | int] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)

    async def complete(self, request: Request) -> Response:
        body = await request.json()
        self.requests.append(body)
        turn = self.turns.pop(0) if self.turns else finish()
        if isinstance(turn, int):
            return JSONResponse({"error": "no"}, turn)
        delta = turn(body["messages"]) if callable(turn) else turn
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}

        async def lines() -> AsyncIterator[str]:
            yield f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n"
            yield f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(lines(), media_type="text/event-stream")
