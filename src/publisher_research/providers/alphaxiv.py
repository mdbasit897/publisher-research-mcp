"""alphaXiv through its official MCP endpoint: https://www.alphaxiv.org/docs/mcp.

Discovery searches spend the account's assistant quota, so alphaXiv is not part of default searches.
"""

from __future__ import annotations

import json
import re
import time

from ..errors import BadResponse, NotFound
from ..identifiers import Identifier
from ..models import Access, Capabilities, Paper, SearchPage, SearchQuery
from .base import Provider, year_of

ENDPOINT = "https://api.alphaxiv.org/mcp/v1"
_ID = r"(\d{4}\.\d{4,5})(?:v\d+)?"


class AlphaXiv(Provider):
    name, label = "alphaxiv", "alphaXiv"
    accepts = ("arxiv",)
    auth_hosts = ("api.alphaxiv.org",)
    windows = [(1, 1.0)]
    in_default_search = False
    caps = Capabilities(search=True, abstract=True, full_text=True,
                        notes="arXiv papers: AI-ranked discovery, AI-generated reports, page-level Q&A, code links. "
                              "Searches use your alphaXiv assistant quota, so name this provider explicitly.")

    def credentials(self):
        key = self.settings.alphaxiv_api_key
        return ({"Authorization": f"Bearer {key}"} if key else {}), {}

    @property
    def configured(self) -> bool:
        return bool(self.settings.alphaxiv_api_key)

    async def _rpc(self, method: str, params: dict, ttl: float) -> dict:
        self.require()
        r = await self.http.request(
            "POST", ENDPOINT, body={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, ttl=ttl,
            headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
            cache_if=lambda resp: b'"isError":true' not in resp.content and b'"error"' not in resp.content[:200])
        messages = [r.text] if r.content_type == "application/json" else [
            "\n".join(ln[5:].lstrip() for ln in ev.splitlines() if ln.startswith("data:"))
            for ev in re.split(r"\r?\n\r?\n", r.text)]
        for m in messages:
            try:
                msg = json.loads(m)
            except ValueError:
                continue
            if "error" in msg:
                raise BadResponse(f"alphaXiv: {msg['error'].get('message', 'error')}", provider=self.name)
            if "result" in msg:
                return msg["result"]
        raise BadResponse("alphaXiv returned no result message", provider=self.name)

    async def call(self, tool: str, args: dict, ttl: float = 86400) -> str:
        res = await self._rpc("tools/call", {"name": tool, "arguments": args}, ttl)
        text = "\n".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
        if res.get("isError"):
            raise BadResponse(f"alphaXiv {tool}: {text[:300]}", provider=self.name)
        return text

    def parse_hits(self, text: str) -> list[Paper]:
        """Entries look like ``[ID=2307.12307] **Title** (link)`` followed by details."""
        out = []
        for chunk in re.split(r"(?=\[ID=)", text)[1:]:
            m = re.match(rf"\[ID={_ID}\]", chunk)
            title = re.search(r"\*\*(.+?)\*\*", chunk, re.S)
            if not m or not title:
                continue
            date = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", chunk)
            # "... · 4 votes · 36 views: abstract preview"
            preview = re.search(r"\bviews?:\s+(.+)", chunk, re.S)
            out.append(Paper(title=" ".join(title.group(1).split()), ids={"arxiv": m.group(1)}, journal="arXiv",
                             doc_type="preprint", date=date.group(1) if date else None,
                             year=year_of(date.group(1)) if date else 2000 + int(m.group(1)[:2]),
                             abstract=" ".join(preview.group(1).split()) if preview else None,
                             url=f"https://www.alphaxiv.org/abs/{m.group(1)}", sources={self.name: time.time()},
                             access=Access(status="free_to_read", full_text=True, via=self.name, evidence="arXiv preprint")))
        return out

    async def search(self, q: SearchQuery) -> SearchPage:
        ignored = [f for f, v in (("author", q.author), ("journal", q.journal), ("doc_type", q.doc_type),
                                  ("subject", q.subject)) if v]
        if q.title and not q.query:
            text = await self.call("lookup_paper", {"query": q.title})
        else:
            terms = [t.strip('" ') for t in re.findall(r'"[^"]+"|[^\s()]+', q.query) if t not in ("AND", "OR", "NOT")]
            args = {"keywords": terms[:8], "question": q.query, "difficulty": 3}
            if q.year_from:
                args["published_after"] = f"{q.year_from}-01-01"
            if q.year_to:
                args["published_before"] = f"{q.year_to}-12-31"
            text = await self.call("discover_papers", args)
        return SearchPage(provider=self.name, papers=self.parse_hits(text)[:q.limit], ignored_filters=ignored,
                          note="AI-ranked list without pagination; uses alphaXiv assistant quota.")

    async def insights(self, arxiv_id: str, mode: str, questions: list[str]) -> str:
        url = f"https://arxiv.org/abs/{arxiv_id}"
        if mode == "ask":
            text = await self.call("answer_pdf_queries", {"paper": arxiv_id, "queries": questions})
        elif mode == "code":
            text = await self.call("get_paper_code", {"url": url})
        else:
            text = await self.call("get_paper_content", {"url": url})
        if not text.strip():
            raise NotFound(f"alphaXiv has no content for {arxiv_id}", provider=self.name)
        return text

    async def probe(self) -> dict:
        text = await self.call("lookup_paper", {"query": "Attention Is All You Need"}, ttl=0)
        hits = self.parse_hits(text)
        return {"ok": any(h.ids["arxiv"] == "1706.03762" for h in hits), "detail": f"title lookup returned {len(hits)} candidates"}

    async def lookup(self, ident: Identifier) -> Paper:
        raise self._unsupported("structured metadata")
