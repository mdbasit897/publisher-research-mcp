"""IEEE Xplore Metadata Search API: https://developer.ieee.org/docs.

Written from the documentation; not yet exercised with an approved key. Metadata and abstracts only:
IEEE's full-text access is a separate product.
"""

from __future__ import annotations

import time

from ..errors import NotFound
from ..identifiers import Identifier
from ..models import Access, Author, Capabilities, Paper, SearchPage, SearchQuery
from .base import Provider, as_int, year_of
from .shared import plain

API = "https://ieeexploreapi.ieee.org/api/v1/search/articles"


class IEEE(Provider):
    name, label = "ieee", "IEEE Xplore"
    doi_prefixes, crossref_member = ("10.1109",), "263"
    accepts = ("doi", "ieee")
    windows = [(1, 0.3)]
    auth_hosts = ("ieeexploreapi.ieee.org",)
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True,
                        notes="Implemented from documentation, awaiting an approved key. No full text through this API.")

    def credentials(self):
        return {}, ({"apikey": self.settings.ieee_api_key} if self.settings.ieee_api_key else {})

    @property
    def configured(self) -> bool:
        return bool(self.settings.ieee_api_key)

    def paper(self, a: dict) -> Paper:
        people = a.get("authors") or {}
        people = people.get("authors", []) if isinstance(people, dict) else people
        terms = [t for group in (a.get("index_terms") or {}).values() for t in (group.get("terms") or [])]
        kind = str(a.get("access_type") or a.get("accessType") or "")
        is_open = kind.lower().replace("_", " ") == "open access"
        date = a.get("publication_date") or str(a.get("publication_year") or "")
        ids = {k: v for k, v in {"doi": (a.get("doi") or "").lower(), "ieee": str(a.get("article_number") or "")}.items() if v}
        pages = "-".join(filter(None, (str(a.get("start_page") or ""), str(a.get("end_page") or ""))))
        return Paper(title=plain(a.get("title")) or "", ids=ids, year=as_int(a.get("publication_year")) or year_of(date),
                     date=date or None, journal=a.get("publication_title"), publisher=a.get("publisher") or "IEEE",
                     volume=str(a.get("volume") or "") or None, issue=str(a.get("issue") or "") or None, pages=pages or None,
                     authors=[Author(name=p.get("full_name", ""), affiliations=[p["affiliation"]] if p.get("affiliation") else [])
                              for p in sorted(people, key=lambda p: as_int(p.get("author_order")) or 0)],
                     doc_type=(a.get("content_type") or "").lower() or None, abstract=plain(a.get("abstract")),
                     keywords=list(dict.fromkeys(terms)), citation_count=as_int(a.get("citing_paper_count")),
                     url=a.get("html_url") or a.get("abstract_url"), sources={self.name: time.time()},
                     access=Access(status="open_access" if is_open else "free_to_read" if kind.lower() == "ephemera"
                                   else "restricted" if kind.lower() == "locked" else "unknown", via=self.name,
                                   evidence=f"IEEE access type: {kind}" if kind else None))

    async def _query(self, params: dict) -> SearchPage:
        self.require()
        data = await self.http.get_json(API, {**params, "format": "json"})
        return SearchPage(provider=self.name, total=as_int(data.get("total_records", data.get("totalfound"))),
                          papers=[self.paper(a) for a in data.get("articles") or []])

    async def search(self, q: SearchQuery) -> SearchPage:
        page = await self._query({
            "querytext": q.query or None, "article_title": q.title, "author": q.author, "publication_title": q.journal,
            "index_terms": q.subject, "start_year": q.year_from, "end_year": q.year_to,
            "content_type": {"article": "Journals", "conference": "Conferences", "book": "Books"}.get(q.doc_type or ""),
            "open_access": "True" if q.open_access_only else None, "max_records": min(q.limit, 200),
            "start_record": q.offset + 1})
        page.ignored_filters = ["doc_type"] if q.doc_type == "review" else []
        return page

    async def lookup(self, ident: Identifier) -> Paper:
        page = await self._query({"article_number" if ident.kind == "ieee" else "doi": ident.value})
        for p in page.papers:
            if p.ids.get(ident.kind) == ident.value:
                return p
        raise NotFound(f"IEEE Xplore has no record for {ident}", provider=self.name)
