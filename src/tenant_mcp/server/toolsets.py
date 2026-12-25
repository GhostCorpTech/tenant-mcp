"""The tool designs a server can offer."""

from __future__ import annotations

from tenant_mcp.server.tools import Toolset
from tenant_mcp.server.toolset_api import API_DESCRIBED_TOOLSET, API_TOOLSET
from tenant_mcp.server.toolset_task import TASK_TOOLSET

TOOLSETS: dict[str, Toolset] = {
    toolset.name: toolset for toolset in (TASK_TOOLSET, API_TOOLSET, API_DESCRIBED_TOOLSET)
}
