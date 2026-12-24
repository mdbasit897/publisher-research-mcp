"""Starts the real server over stdio, without credentials."""

import json
import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def test_stdio_server(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.endswith(("_KEY", "_TOKEN"))}
    env |= {"PUBLISHER_RESEARCH_HOME": str(tmp_path), "PUBLISHER_RESEARCH_LOCK_DIR": str(tmp_path / "locks")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "publisher_research.server"], env=env)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = {t.name: t for t in (await s.list_tools()).tools}
        assert len(tools) == 13 and all(t.description for t in tools.values())
        size = sum(len(json.dumps(t.model_dump(mode="json", exclude_none=True))) for t in tools.values())
        assert size < 24_000, size  # every definition costs context
        out = json.loads((await s.call_tool("list_providers", {})).content[0].text)
        assert out["credentials_set"]["ELSEVIER_API_KEY"] is False and len(out["providers"]) == 12
        out = json.loads((await s.call_tool("get_full_text", {"identifier": "not-an-id"})).content[0].text)
        assert out["error"] == "invalid_identifier" and out["action"]
        bad = await s.call_tool("search_papers", {"query": "x", "limit_per_provider": 999})
        assert bad.is_error
