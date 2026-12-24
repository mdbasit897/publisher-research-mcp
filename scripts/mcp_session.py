"""End-to-end check through a real MCP client session: search, access, outline, section, table, citation export."""

import asyncio
import json
import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def main() -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "publisher_research.server"], env=dict(os.environ))
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = (await s.list_tools()).tools
        print(f"{len(tools)} tools, definitions ~{sum(len(json.dumps(t.model_dump(mode='json', exclude_none=True))) for t in tools) // 4} tokens")

        async def call(name, **args):
            res = await s.call_tool(name, args)
            text = res.content[0].text
            print(f"{name}: {'PROTOCOL ERROR ' if res.is_error else ''}~{len(text) // 4} tokens")
            return json.loads(text)
        found = await call("search_papers", query="heart rate variability AND norms", providers=["europepmc", "frontiers"], limit_per_provider=5)
        print("  ", found["unique"], "unique,", found["duplicates_merged"], "duplicates merged")
        doi = "10.3389/fpubh.2017.00258"
        print("  ", (await call("check_access", identifiers=[doi]))[0]["full_text_retrievable"])
        print("  ", (await call("get_full_text", identifier=doi))["counts"])
        print("  ", (await call("read_sections", identifier=doi, sections=["SDNN"], max_chars=600))["text"][:120].replace("\n", " "))
        print("  ", (await call("get_media", identifier=doi, ids=["T1"]))["items"][0]["content"][:100].replace("\n", " "))
        print("  ", (await call("export_citations", identifiers=[doi], format="bibtex"))["text"][:80].replace("\n", " "))


asyncio.run(main())
