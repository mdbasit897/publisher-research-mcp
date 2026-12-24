"""Retrieve recent open articles from each publisher and report what was extracted and the token savings.

Counts describe the parsed document; they are not compared with a hand-checked reference.
Usage: .venv/bin/python scripts/evaluate.py [articles_per_publisher]
"""

import asyncio
import json
import re
import sys

from publisher_research.errors import PublisherError
from publisher_research.models import SearchQuery
from publisher_research.service import Service


async def main(n: int) -> None:
    s = Service()
    rows = []

    async def one(name: str) -> None:
        found = await s.search(SearchQuery(query="glucose AND wearable", limit=n, year_from=2021, open_access_only=True), [name], 0)
        for p in found.get("papers", []):
            try:
                out = await s.outline(p["id"], False)
                doc, _ = await s.document(p["id"])
            except PublisherError as exc:
                rows.append({"publisher": name, "id": p["id"], "failed": exc.code})
                continue
            body = sum(len(x.text) for x in doc.sections)
            text = "\n".join(x.text for x in doc.sections)
            rows.append({"publisher": name, "id": p["id"], "via": doc.provider, "sections": len(doc.sections),
                         "empty_leaf_sections": sum(not x.text and not any(y.id.startswith(x.id + ".") for y in doc.sections)
                                                    for x in doc.sections),
                         "references": len(doc.references), "with_doi": sum(bool(r.doi) for r in doc.references),
                         "tables": sum(m.kind == "table" for m in doc.media),
                         "tables_with_data": sum(m.kind == "table" and bool(m.content) for m in doc.media),
                         "has_methods": any("methods" in x.kinds for x in doc.sections),
                         "has_results": any("results" in x.kinds for x in doc.sections),
                         "leftover_markup": len(re.findall(r"</?[a-z][^>]{0,40}>", text)),
                         "full_text_tokens": body // 4, "outline_tokens": len(json.dumps(out)) // 4})
    names = ["plos", "frontiers", "mdpi", "jmir"] + (["sciencedirect"] if s.providers["sciencedirect"].configured else [])
    await asyncio.gather(*(one(x) for x in names))
    await s.aclose()
    for r in sorted(rows, key=lambda r: r["publisher"]):
        print(json.dumps(r))
    ok = [r for r in rows if "failed" not in r]
    print(f"\nretrieved {len(ok)}/{len(rows)}")
    if ok:
        print(f"mean full text {sum(r['full_text_tokens'] for r in ok) // len(ok)} tokens, "
              f"mean outline {sum(r['outline_tokens'] for r in ok) // len(ok)} tokens")


asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 3))
