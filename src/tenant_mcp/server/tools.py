"""What a tool is, independent of which tool design it belongs to."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from mcp.types import Tool, ToolAnnotations
from pydantic import BaseModel, ConfigDict

from tenant_mcp.crm.queries import CrmQueries

type ToolScope = Literal["crm:read", "crm:write"]


class Args(BaseModel):
    """Base for tool arguments: an unknown argument is an error the model can read and fix."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


@dataclass(frozen=True, slots=True)
class Confirmation:
    """A question for the person behind the agent before a dangerous action runs."""

    message: str
    # What the person agrees to. If it differs when the answer arrives, they are asked again.
    subject_matter: Any


@dataclass(frozen=True, slots=True)
class ToolSpec[A: Args]:
    name: str
    description: str
    args: type[A]
    run: Callable[[CrmQueries, A], Awaitable[Any]]
    scope: ToolScope = "crm:read"
    # Returns the question to ask, or None if this particular call is harmless.
    confirm: Callable[[CrmQueries, A], Awaitable[Confirmation | None]] | None = None
    # True if running the call twice creates two records. Such calls are deduplicated.
    creates: Callable[[A], bool] | None = None

    def definition(self) -> Tool:
        return Tool(
            name=self.name,
            description=self.description,
            input_schema=_clean(self.args.model_json_schema()),
            annotations=ToolAnnotations(
                read_only_hint=self.scope == "crm:read",
                destructive_hint=self.confirm is not None,
                open_world_hint=False,
            ),
        )


type AnyTool = ToolSpec[Any]


@dataclass(frozen=True, slots=True)
class Toolset:
    name: str
    instructions: str
    tools: tuple[AnyTool, ...]

    def __post_init__(self) -> None:
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError(f"duplicate tool names in toolset {self.name}")


def _clean(schema: Any) -> Any:
    """Drop generated noise the model pays for: titles, and "or null" on optional arguments."""
    if isinstance(schema, list):
        return [_clean(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key == "title" and isinstance(value, str):
            continue
        if key == "properties":  # property names are data, not schema keywords
            out[key] = {name: _clean(sub) for name, sub in value.items()}
            continue
        out[key] = _clean(value)
    options = out.get("anyOf")
    if isinstance(options, list) and {"type": "null"} in options:
        rest = [option for option in options if option != {"type": "null"}]
        if len(rest) == 1:
            out.pop("anyOf")
            if out.get("default", 0) is None:
                out.pop("default")
            out = {**rest[0], **out}
    return out
