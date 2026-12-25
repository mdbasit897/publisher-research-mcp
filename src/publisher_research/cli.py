"""Command line for setup checks and maintenance; the research tools themselves are exposed over MCP."""

from __future__ import annotations

import argparse
import asyncio
import json

from .errors import PublisherError
from .logs import redact


async def _run(a: argparse.Namespace):
    from .service import Service
    s = Service()
    try:
        if a.cmd == "status":
            return await s.status(a.providers if a.live else None)
        if a.cmd == "search":
            from .models import SearchQuery
            return await s.search(SearchQuery(query=a.query, limit=a.limit), a.provider or None, 200)
        if a.cmd == "access":
            return await s.check_access(a.ids)
        if a.cmd == "outline":
            return await s.outline(a.id, a.refresh, a.allow_preprint)
        if a.cmd == "read":
            return await s.read(a.id, a.sections, 0, 20000)
        return {"removed_entries": s.cache.purge(a.provider, a.expired)}
    finally:
        await s.aclose()


def main() -> None:
    ap = argparse.ArgumentParser(prog="publisher-research", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status", help="credentials (yes/no only) and provider state")
    p.add_argument("--live", action="store_true", help="send one small request to each configured provider")
    p.add_argument("providers", nargs="*")
    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument("-p", "--provider", action="append")
    p.add_argument("-n", "--limit", type=int, default=5)
    p = sub.add_parser("access", help="access status per article")
    p.add_argument("ids", nargs="+")
    p = sub.add_parser("outline", help="retrieve full text and show its outline")
    p.add_argument("id")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--allow-preprint", action="store_true", help="accept a preprint if the published version is unavailable")
    p = sub.add_parser("read")
    p.add_argument("id")
    p.add_argument("sections", nargs="+")
    p = sub.add_parser("purge", help="delete cached responses and stored full text")
    p.add_argument("--provider")
    p.add_argument("--expired", action="store_true")
    try:
        out = asyncio.run(_run(ap.parse_args()))
    except PublisherError as exc:
        out = {**exc.as_dict(), "attempts": getattr(exc, "attempts", None)}
    print(redact(json.dumps(out, ensure_ascii=False, indent=1, default=str)))


if __name__ == "__main__":
    main()
