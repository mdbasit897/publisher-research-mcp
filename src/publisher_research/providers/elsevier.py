"""Elsevier: ScienceDirect (search, full text, files) and Scopus (search, abstracts, references, citing works).

https://dev.elsevier.com/api_docs.html. The key alone returns metadata; full text also needs an
entitlement, which Elsevier recognises from the caller's network address or an institution token.
"""

from __future__ import annotations

import re
import time

from ..errors import AccessRestricted, AuthFailed, NotFound, PublisherError
from ..identifiers import Identifier
from ..models import Access, Author, Capabilities, Document, Paper, Reference, SearchPage, SearchQuery
from ..parsing.common import parse_xml, strip_ns
from ..parsing.elsevier import has_body, parse_elsevier
from .base import Provider, as_int, quoted, year_of
from .shared import plain

API = "https://api.elsevier.com/content"
_PATH = {"doi": "doi", "pii": "pii", "eid": "eid", "scopus_id": "scopus_id", "pmid": "pubmed_id"}


def as_list(v) -> list:
    return [] if v is None else v if isinstance(v, list) else [v]


def text_of(v) -> str | None:
    """Elsevier JSON wraps text as "x" or {"$": "x"} depending on the endpoint."""
    if isinstance(v, dict):
        v = v.get("$")
    return str(v) if v not in (None, "") else None


def explain_refusal(status: int, text: str) -> tuple[str, str] | None:
    if "configuration settings insufficient" in text:
        return ("Elsevier accepted the key, but this network is not entitled to this resource",
                "If every article is refused, connect to the university network or VPN (or start the ELSEVIER_PROXY tunnel). If "
                "only some are, the institution does not subscribe to that title, year or product.")
    if status == 401 or "APIKEY_INVALID" in text:
        return "Elsevier rejected the API key", "Check ELSEVIER_API_KEY at https://dev.elsevier.com/apikey/manage."
    return None


class _Elsevier(Provider):
    auth_hosts = ("api.elsevier.com",)

    def __init__(self, settings, pool, shared=None):
        super().__init__(settings, pool, shared)
        self.http.explain = explain_refusal

    @property
    def proxy(self) -> str | None:
        return self.settings.elsevier_proxy

    def credentials(self):
        h = {}
        if self.settings.elsevier_api_key:
            h["X-ELS-APIKey"] = self.settings.elsevier_api_key
            if self.settings.elsevier_inst_token:
                h["X-ELS-Insttoken"] = self.settings.elsevier_inst_token
        return h, {}

    @property
    def configured(self) -> bool:
        return bool(self.settings.elsevier_api_key)

    @staticmethod
    def path(ids: dict[str, str], order: tuple[str, ...]) -> str:
        for k in order:
            if ids.get(k):
                return f"{_PATH[k]}/{ids[k]}"
        raise NotFound("no identifier usable with Elsevier", action="Pass a DOI, PII, EID or Scopus id.")


class ScienceDirect(_Elsevier):
    name, label = "sciencedirect", "Elsevier ScienceDirect"
    doi_prefixes = ("10.1016", "10.1006", "10.1053", "10.1054", "10.1067", "10.1078")
    crossref_member = "78"
    accepts = ("doi", "pii", "eid", "pmid")
    windows = [(1, 0.6)]  # Search v2 allows 2/s, and two at the same instant already drew a 429
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, full_text=True, references=True,
                        supplementary=True, notes="Full text needs a subscribed network address or institution token, "
                                                  "except for open-access articles.")
    ORDER = ("pii", "doi", "eid", "pmid")

    async def search(self, q: SearchQuery) -> SearchPage:
        self.require()
        body: dict = {k: v[:250] for k, v in (("qs", q.query), ("title", q.title), ("authors", q.author),
                                              ("pub", q.journal and quoted(q.journal))) if v}
        if q.year_from or q.year_to:
            body["date"] = f"{q.year_from or 1823}-{q.year_to or time.gmtime().tm_year + 1}"
        if q.open_access_only:
            body["filters"] = {"openAccess": True}
        # Page sizes are limited to 10/25/50/100, so ask for an aligned block and slice it.
        show = next(s for s in (10, 25, 50, 100) if s >= min(q.limit, 100))
        skip = q.offset % show
        if skip + q.limit > show and show < 100:
            show = next((s for s in (25, 50, 100) if q.offset % s + q.limit <= s), 100)
            skip = q.offset % show
        body["display"] = {"offset": q.offset - skip, "show": show, "sortBy": "relevance"}
        r = await self.http.request("PUT", f"{API}/search/sciencedirect", body=body, headers={"Accept": "application/json"})
        data = r.json()
        papers = [self._hit(h) for h in data.get("results") or []][skip:skip + q.limit]
        ignored = [f for f, v in (("doc_type", q.doc_type), ("subject", q.subject)) if v]
        return SearchPage(provider=self.name, total=data.get("resultsFound"), papers=papers, ignored_filters=ignored,
                          note="Query cut to 250 characters (API limit)." if len(q.query) > 250 else None)

    def _hit(self, h: dict) -> Paper:
        ids = {k: v for k, v in {"doi": (h.get("doi") or "").lower(), "pii": h.get("pii")}.items() if v}
        pages = h.get("pages") or {}
        vol = h.get("volumeIssue") or ""
        m = re.search(r"Volume (\S+?)(?:,|$)(?:.*?Issues? (\S+?)(?:,|$))?", vol)
        oa = bool(h.get("openAccess"))
        return Paper(title=plain(h.get("title")) or "", ids=ids, date=h.get("publicationDate"),
                     year=year_of(h.get("publicationDate")), journal=h.get("sourceTitle"), publisher="Elsevier",
                     volume=m.group(1) if m else None, issue=m.group(2) if m else None,
                     authors=[Author(name=a["name"]) for a in sorted(h.get("authors") or [], key=lambda a: a.get("order", 0))],
                     pages="-".join(filter(None, (pages.get("first"), pages.get("last")))) or None, url=h.get("uri"),
                     sources={self.name: time.time()},
                     access=Access(status="open_access" if oa else "unknown", via=self.name,
                                   evidence="ScienceDirect open-access flag" if oa else
                                   "not open access; entitlement is checked per article (check_access)"))

    async def lookup(self, ident: Identifier) -> Paper:
        self.require()
        data = await self.http.get_json(f"{API}/article/{_PATH[ident.kind]}/{ident.value}", {"view": "META_ABS"})
        c = data["full-text-retrieval-response"]["coredata"]
        doi = (text_of(c.get("prism:doi")) or "").lower()
        ids = {k: v for k, v in {"doi": doi, "eid": text_of(c.get("eid")),
                                 "pii": re.sub(r"\W", "", text_of(c.get("pii")) or "")}.items() if v}
        oa = text_of(c.get("openaccess")) in ("1", "true") or text_of(c.get("openaccessArticle")) == "true"
        date = text_of(c.get("prism:coverDate"))
        return Paper(title=plain(text_of(c.get("dc:title"))) or "", ids=ids, date=date, year=year_of(date),
                     authors=[Author(name=text_of(a) or "") for a in as_list(c.get("dc:creator"))],
                     journal=text_of(c.get("prism:publicationName")), publisher=text_of(c.get("prism:publisher")) or "Elsevier",
                     volume=text_of(c.get("prism:volume")), issue=text_of(c.get("prism:number")),
                     pages=text_of(c.get("prism:pageRange")), abstract=plain(text_of(c.get("dc:description"))),
                     keywords=[k for k in (text_of(s) for s in as_list(c.get("dcterms:subject"))) if k],
                     doc_type=(text_of(c.get("pubType")) or "").strip().lower() or None,
                     url=f"https://www.sciencedirect.com/science/article/pii/{ids.get('pii', '')}",
                     sources={self.name: time.time()},
                     access=Access(status="open_access" if oa else "unknown", via=self.name,
                                   license=text_of(c.get("openaccessUserLicense")),
                                   evidence="ScienceDirect open-access flag" if oa else None))

    async def _article(self, paper: Paper, view: str) -> tuple[bytes, str]:
        """FULL is cached only when it contains a body, so an off-campus reply never hides later access."""
        r = await self.http.request(
            "GET", f"{API}/article/{self.path(paper.ids, self.ORDER)}", params={"view": view}, headers={"Accept": "text/xml"},
            ttl=self.settings.fulltext_cache_days * 86400 if view == "FULL" else 0,
            cache_if=lambda resp: has_body(strip_ns(parse_xml(resp.content))))
        return r.content, r.url

    async def full_text(self, paper: Paper) -> Document:
        self.require()
        try:
            data, url = await self._article(paper, "FULL")
        except AuthFailed as exc:
            raise AccessRestricted(exc.message, provider=self.name, status=exc.status, action=exc.action) from exc
        doc, full = parse_elsevier(data, paper_key=paper.key, source_url=url)
        if not full:
            raise AccessRestricted(
                "Elsevier returned no article body: no entitlement for this article from this network", provider=self.name,
                action="Connect to the university network (or set ELSEVIER_INST_TOKEN). If you already are, the library may "
                       "not subscribe to this title or year.")
        return doc

    async def check_access(self, paper: Paper) -> Access | None:
        """Ask Elsevier's entitlement view; if its answer is unclear, find out by retrieving the article."""
        self.require()
        try:
            data = await self.http.get_json(f"{API}/article/{self.path(paper.ids, self.ORDER)}", {"view": "ENTITLED"}, ttl=0)
            status = (data.get("document-entitlement") or {}).get("status")
        except AuthFailed as exc:
            return Access(status="restricted", full_text=False, via=self.name, evidence=exc.message)
        if status in ("ENTITLED", "OPEN_ACCESS"):
            return Access(status="subscribed" if status == "ENTITLED" else "open_access", full_text=True, via=self.name,
                          evidence=f"Elsevier's entitlement check answered {status}")
        try:
            return (await self.full_text(paper)).access
        except AccessRestricted as exc:
            return Access(status="restricted", full_text=False, via=self.name, evidence=exc.message)

    async def pdf(self, paper: Paper) -> tuple[bytes, str, Access]:
        self.require()
        r = await self.http.request("GET", f"{API}/article/{self.path(paper.ids, self.ORDER)}",
                                    headers={"Accept": "application/pdf"}, ttl=0)
        if not r.content.startswith(b"%PDF"):
            raise AccessRestricted("Elsevier did not return a PDF for this article", provider=self.name)
        if "first page" in r.headers.get("x-els-status", ""):  # sent with HTTP 200
            raise AccessRestricted("Elsevier's API supplies only the first page of this PDF to this key", provider=self.name,
                                   action="Use get_full_text for the complete text, or download the PDF from ScienceDirect in a "
                                          "browser on the university network.")
        access = await self.check_access(paper) or Access()
        access.version = "published"
        return r.content, r.url, access

    async def files(self, paper: Paper) -> list[dict]:
        """Objects attached to an article: figures and supplementary files (mmc*)."""
        self.require()
        data = await self.http.get_json(f"{API}/object/{self.path(paper.ids, ('pii', 'doi'))}", {"view": "META"})
        root = data.get("attachment-metadata-response") or data
        return [{"ref": a.get("ref") or a.get("attachment-eid") or a.get("eid"), "filename": a.get("filename"),
                 "type": a.get("type") or a.get("multimediatype"), "mimetype": a.get("mimetype"), "bytes": as_int(a.get("size")),
                 "url": a.get("prism:url") or a.get("url")} for a in as_list(root.get("attachment"))]

    async def probe(self) -> dict:
        """Entitlement test on one subscription article (Artificial Intelligence in Medicine, 2020)."""
        self.require()
        page = await self.search(SearchQuery(query="machine learning", limit=1))
        sample = Paper(title="", ids={"doi": "10.1016/j.artmed.2019.101785"})
        try:
            access = (await self.full_text(sample)).access  # stronger proof than the entitlement view
        except AccessRestricted as exc:
            access = Access(status="restricted", evidence=exc.message)
        return {"ok": page.total is not None, "detail": f"search returned {page.total} matches",
                "institutional_full_text": access.status == "subscribed", "evidence": access.evidence}


class Scopus(_Elsevier):
    name, label = "scopus", "Elsevier Scopus"
    skip_after_refusal = True  # often not part of an institution's ScienceDirect agreement
    accepts = ("doi", "eid", "scopus_id", "pii", "pmid")
    windows = [(4, 1.0)]
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, references=True, citations=True,
                        notes="Abstracts, author lists and references need an institutional Scopus subscription.")
    _complete_ok: bool | None = None  # does this key get the COMPLETE search view?

    def _hit(self, e: dict) -> Paper:
        ids = {k: v for k, v in {"doi": (e.get("prism:doi") or "").lower(), "eid": e.get("eid"),
                                 "scopus_id": (e.get("dc:identifier") or "").removeprefix("SCOPUS_ID:"),
                                 "pmid": e.get("pubmed-id"), "pii": re.sub(r"\W", "", e.get("pii") or "")}.items() if v}
        authors = [Author(name=a.get("authname") or "") for a in as_list(e.get("author"))]
        if not authors and e.get("dc:creator"):
            authors = [Author(name=e["dc:creator"])]
        oa = str(e.get("openaccess")) == "1" or e.get("openaccessFlag") is True
        return Paper(title=plain(e.get("dc:title")) or "", ids=ids, authors=authors, date=e.get("prism:coverDate"),
                     year=year_of(e.get("prism:coverDate")), journal=e.get("prism:publicationName"),
                     volume=e.get("prism:volume"), issue=e.get("prism:issueIdentifier"), pages=e.get("prism:pageRange"),
                     doc_type=(e.get("subtypeDescription") or "").lower() or None, abstract=plain(e.get("dc:description")),
                     keywords=[k.strip() for k in (e.get("authkeywords") or "").split("|") if k.strip()],
                     citation_count=as_int(e.get("citedby-count")), sources={self.name: time.time()},
                     access=Access(status="open_access" if oa else "unknown", via=self.name,
                                   evidence="Scopus open-access flag" if oa else None),
                     extra={} if len(authors) > 1 else {"authors_incomplete": True})

    async def _search(self, query: str, limit: int, offset: int) -> SearchPage:
        note = None
        for view in ("COMPLETE", "STANDARD"):
            if view == "COMPLETE" and self._complete_ok is False:
                continue
            try:
                data = await self.http.get_json(f"{API}/search/scopus", {
                    "query": query, "count": min(limit, 25), "start": offset, "view": view, "sort": "relevancy"})
                if view == "COMPLETE":
                    self._complete_ok = True
                break
            except AuthFailed:
                if view == "STANDARD":
                    raise
                self._complete_ok = False
        if not self._complete_ok:
            note = "This key gets the STANDARD view only: first author and no abstract."
        res = data["search-results"]
        hits = [self._hit(e) for e in res.get("entry") or [] if not e.get("error")]
        return SearchPage(provider=self.name, total=as_int(res.get("opensearch:totalResults")), papers=hits, note=note)

    async def search(self, q: SearchQuery) -> SearchPage:
        self.require()
        native = re.search(r"\b[A-Z]{3,}(-[A-Z]+)*\(", q.query)
        parts = [q.query if native else f"TITLE-ABS-KEY({q.query})"] if q.query else []
        parts += [f"{f}({v})" for f, v in (("TITLE", q.title), ("AUTH", q.author), ("SRCTITLE", q.journal and quoted(q.journal)),
                                           ("SUBJAREA", q.subject if re.fullmatch(r"[A-Z]{4}", q.subject or "") else None)) if v]
        if q.year_from:
            parts.append(f"PUBYEAR > {q.year_from - 1}")
        if q.year_to:
            parts.append(f"PUBYEAR < {q.year_to + 1}")
        if q.doc_type:
            parts.append(f"DOCTYPE({ {'article': 'ar', 'review': 're', 'conference': 'cp', 'book': 'ch'}[q.doc_type]})")
        if q.open_access_only:
            parts.append("OPENACCESS(1)")
        page = await self._search(" AND ".join(parts), q.limit, q.offset)
        if q.subject and not re.fullmatch(r"[A-Z]{4}", q.subject):
            page.ignored_filters.append("subject (Scopus expects a four-letter area code such as MEDI or COMP)")
        return page

    async def lookup(self, ident: Identifier) -> Paper:
        self.require()
        url = f"{API}/abstract/{_PATH[ident.kind]}/{ident.value}"
        try:
            data = await self.http.get_json(url, {"view": "META_ABS"})
        except AuthFailed:
            data = await self.http.get_json(url, {"view": "META"})
        root = data["abstracts-retrieval-response"]
        p = self._hit(root["coredata"])
        names = [text_of(a.get("ce:indexed-name")) or "" for a in as_list((root.get("authors") or {}).get("author"))]
        if names:
            p.authors = [Author(name=n) for n in names if n]
            p.extra.pop("authors_incomplete", None)
        return p

    async def references(self, paper: Paper, limit: int, page: int) -> tuple[list[Reference], int | None]:
        self.require()
        start = (page - 1) * limit + 1
        data = await self.http.get_json(f"{API}/abstract/{self.path(paper.ids, ('eid', 'scopus_id', 'doi', 'pii'))}",
                                        {"view": "REF", "startref": start, "refcount": limit})
        refs = data["abstracts-retrieval-response"].get("references") or {}
        out = []
        for i, r in enumerate(as_list(refs.get("reference")), start):
            names = [a.get("ce:indexed-name") or "" for a in as_list((r.get("author-list") or {}).get("author")) if a]
            title, src, date = r.get("title"), r.get("sourcetitle"), r.get("prism:coverDate") or ""
            year = year_of(date)
            out.append(Reference(n=as_int(r.get("@id")) or i, title=title, doi=(r.get("ce:doi") or "").lower() or None,
                                 year=str(year) if year else None,
                                 text=". ".join(filter(None, (", ".join(names[:3]), title, src, date[:4])))))
        return out, as_int(refs.get("@total-references"))

    async def citations(self, paper: Paper, limit: int, page: int) -> SearchPage:
        self.require()
        eid = paper.ids.get("eid", "")
        if not eid.startswith("2-s2.0-"):
            ident = next((Identifier(k, paper.ids[k]) for k in ("scopus_id", "doi", "pii", "pmid") if paper.ids.get(k)), None)
            if ident is None:
                raise NotFound("no identifier usable with Scopus", provider=self.name)
            eid = (await self.lookup(ident)).ids["eid"]
        return await self._search(f"REFEID({eid})", limit, (page - 1) * min(limit, 25))

    async def probe(self) -> dict:
        self.require()
        page = await self.search(SearchQuery(query="machine learning", limit=1))
        return {"ok": bool(page.papers), "detail": f"search returned {page.total} matches",
                "abstracts_and_full_author_lists": bool(self._complete_ok)}
