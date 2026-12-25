"""Springer Nature (Springer, Nature, BMC, Palgrave).

Meta API v2 for discovery and Open Access API (JATS) for full text: https://dev.springernature.com/docs/.
Subscription full text is a separate, contract-based TDM API and is not used here.
"""

from __future__ import annotations

import time

from ..errors import AccessRestricted, MissingCredentials, NotFound
from ..http import HttpClient
from ..identifiers import Identifier
from ..models import Access, Author, Capabilities, Document, Paper, SearchPage, SearchQuery
from ..parsing.jats import parse_jats
from .base import Provider, quoted, year_of
from .shared import plain

API = "https://api.springernature.com"


class Springer(Provider):
    name, label = "springer", "Springer Nature"
    doi_prefixes = ("10.1007", "10.1038", "10.1186", "10.1057", "10.1140", "10.1023", "10.1245", "10.1365")
    crossref_member = "297"
    accepts = ("doi",)
    windows = [(1, 0.7)]
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, full_text=True, references=True,
                        supplementary=True, notes="Full text (JATS) for open-access articles only; subscription full text "
                                                  "needs Springer Nature's separate TDM agreement.")
    PAGE_MAX = 25  # basic plan

    @property
    def configured(self) -> bool:
        return bool(self.settings.springer_meta_key or self.settings.springer_oa_key)

    auth_hosts = ("api.springernature.com",)

    def __init__(self, settings, pool, shared=None):
        super().__init__(settings, pool, shared)
        # Two products with separate keys on one host: one client each, one shared pace.
        self.oa_http = HttpClient(pool, self.name, self.windows, settings.lock_dir, auth_hosts=self.auth_hosts,
                                  auth_params={"api_key": settings.springer_oa_key or ""},
                                  ttl=settings.cache_days * 86400)

    def credentials(self):
        return {}, {"api_key": self.settings.springer_meta_key or ""}

    async def _get(self, path: str, key: str | None, var: str, params: dict):
        if not key:
            raise MissingCredentials(f"Springer Nature {path.split('/')[0]} API key is not set", provider=self.name,
                                     action=f"Set {var} in the server's .env file.")
        client = self.http if path.startswith("meta") else self.oa_http
        return await client.request("GET", f"{API}/{path}", params=params)

    def paper(self, r: dict) -> Paper:
        doi = (r.get("doi") or r.get("identifier", "").removeprefix("doi:")).lower()
        ab = r.get("abstract")
        if isinstance(ab, dict):
            ab = " ".join(str(x) for v in ab.values() for x in (v if isinstance(v, list) else [v]))
        oa = str(r.get("openaccess")).lower() == "true"
        genre = r.get("genre")
        genre = ", ".join(genre) if isinstance(genre, list) else genre
        kind = (genre or r.get("contentType") or "").lower()
        pages = "-".join(filter(None, (r.get("startingPage"), r.get("endingPage"))))
        return Paper(title=plain(r.get("title")) or "", ids={"doi": doi} if doi else {}, date=r.get("publicationDate"),
                     year=year_of(r.get("publicationDate")), journal=r.get("publicationName"),
                     publisher=r.get("publisher") or "Springer Nature", volume=r.get("volume") or None,
                     issue=r.get("number") or None, pages=pages or None, doc_type=kind or None, abstract=plain(ab),
                     authors=[Author(name=c.get("creator", ""), orcid=c.get("ORCID")) for c in r.get("creators") or []],
                     keywords=[k for k in r.get("keyword") or [] if isinstance(k, str)],
                     url=f"https://doi.org/{doi}" if doi else None, sources={self.name: time.time()},
                     notices=[genre] if genre and any(w in kind for w in ("retract", "correction", "erratum")) else [],
                     access=Access(status="open_access" if oa else "unknown", via=self.name, full_text=oa or None,
                                   evidence="Springer Nature open-access flag" if oa else None))

    async def _meta(self, query: str, limit: int, start: int) -> SearchPage:
        path, key, var = "meta/v2/json", self.settings.springer_meta_key, "SPRINGER_META_API_KEY"
        if not key:  # the open-access index still allows discovery
            path, key, var = "openaccess/json", self.settings.springer_oa_key, "SPRINGER_OPENACCESS_API_KEY"
        data = (await self._get(path, key, var, {"q": query, "p": min(limit, self.PAGE_MAX), "s": start})).json()
        total = next((r.get("total") for r in data.get("result") or []), None)
        return SearchPage(provider=self.name, total=int(total) if total is not None else None,
                          papers=[self.paper(r) for r in data.get("records") or []],
                          note="Open-access articles only (no Meta API key)." if path.startswith("open") else None)

    async def search(self, q: SearchQuery) -> SearchPage:
        self.require()
        parts = [f"({q.query})" if " OR " in q.query else q.query] if q.query else []
        parts += [f"{f}:{quoted(v)}" for f, v in (("title", q.title), ("name", q.author), ("journal", q.journal),
                                                  ("subject", q.subject)) if v]
        if q.year_from:
            parts.append(f"datefrom:{q.year_from}-01-01")
        if q.year_to:
            parts.append(f"dateto:{q.year_to}-12-31")
        if q.open_access_only and self.settings.springer_meta_key:
            parts.append("openaccess:true")
        ignored = []
        if q.doc_type == "review":
            parts.append('articletype:"ReviewPaper"')
        elif q.doc_type == "book":
            parts.append("type:Book")
        elif q.doc_type:
            ignored.append("doc_type")
        page = await self._meta(" AND ".join(parts), q.limit, q.offset + 1)
        page.ignored_filters = ignored
        return page

    async def lookup(self, ident: Identifier) -> Paper:
        self.require()
        page = await self._meta(f"doi:{ident.value}", 1, 1)
        if not page.papers or page.papers[0].ids.get("doi") != ident.value:
            raise NotFound(f"Springer Nature has no record for {ident.value}", provider=self.name)
        return page.papers[0]

    async def full_text(self, paper: Paper) -> Document:
        doi = paper.ids["doi"]
        r = await self._get("openaccess/jats", self.settings.springer_oa_key, "SPRINGER_OPENACCESS_API_KEY",
                            {"q": f"doi:{doi}", "p": 1, "s": 1})
        if b"<article" not in r.content:
            raise AccessRestricted("not in Springer Nature's open-access collection", provider=self.name,
                                   action="Subscription articles can be read on link.springer.com through your library.")
        doc = parse_jats(r.content, paper_key=paper.key, provider=self.name, source_url=r.url, doi=doi,
                         access=Access(status="open_access", full_text=True, via=self.name, version="published",
                                       evidence="Springer Nature Open Access API"))
        return doc
