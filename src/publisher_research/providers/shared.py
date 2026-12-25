"""Cross-publisher services used to resolve metadata, access and open full text."""

from __future__ import annotations

import asyncio
import html
import re
import time

from ..errors import AccessRestricted, MissingCredentials, NotFound, PublisherError
from ..identifiers import Identifier, clean_doi
from ..models import Access, Author, Capabilities, Document, Paper, SearchPage, SearchQuery
from ..parsing.common import parse_xml, squash, strip_ns
from ..parsing.jats import parse_jats
from ..parsing.pdf import parse_pdf
from .base import Provider, as_int, quoted, year_of

OPEN_LICENSE = re.compile(r"creativecommons\.org/(licenses|publicdomain)|^cc[ -]?(by|0)", re.I)


def plain(text: str | None) -> str | None:
    """Strip JATS/HTML markup from an abstract or title."""
    if not text:
        return None
    text = re.sub(r"</?(jats:)?(title|p|sec|h\d|br)[^>]*>", " ", text)
    return squash(html.unescape(re.sub(r"<[^>]+>", "", text))) or None


class Crossref(Provider):
    """https://www.crossref.org/documentation/retrieve-metadata/rest-api/"""
    name, label = "crossref", "Crossref"
    caps = Capabilities(search=True, metadata=True, abstract=True, references=True,
                        notes="Metadata as deposited by publishers; relevance ranking only (no Boolean operators).")
    windows = [(1, 1.0)]  # response headers of the public pool: 1 list query/second,
    concurrency = 1  # and one request at a time
    accepts = ("doi", "pii")
    auth_hosts = ("api.crossref.org",)
    BASE = "https://api.crossref.org/works"
    SELECT = ("DOI,title,subtitle,author,issued,container-title,publisher,volume,issue,page,article-number,type,abstract,"
              "is-referenced-by-count,license,updated-by,member")

    def __init__(self, settings, pool, shared=None):
        super().__init__(settings, pool, shared)
        self._batch: dict[str, dict] = {}

    async def preload(self, dois: list[str]) -> None:
        """Fetch many DOIs in one request; ``lookup`` then answers from memory."""
        todo = [d for d in dict.fromkeys(dois) if d not in self._batch and "," not in d]
        if len(todo) < 4:
            return
        data = await self.http.get_json(self.BASE, {"filter": ",".join(f"doi:{d}" for d in todo), "rows": len(todo)})
        if len(self._batch) > 500:
            self._batch.clear()
        self._batch |= {m["DOI"].lower(): m for m in data["message"]["items"]}

    def credentials(self):
        return {}, ({"mailto": self.settings.contact_email} if self.settings.contact_email else {})

    def paper(self, m: dict) -> Paper:
        lic = next((x["URL"] for x in m.get("license") or [] if OPEN_LICENSE.search(x.get("URL", ""))), None)
        parts = ((m.get("issued") or {}).get("date-parts") or [[None]])[0]
        date = "-".join(f"{p:02d}" for p in parts if p) if parts and parts[0] else None
        title = (m.get("title") or [""])[0]
        if m.get("subtitle"):
            title += f": {m['subtitle'][0]}"
        notices = [f"{u.get('type', 'update')} notice: https://doi.org/{u.get('DOI')}" for u in m.get("updated-by") or []]
        doi = m["DOI"].lower()
        return Paper(
            title=plain(title) or "", ids={"doi": doi}, year=parts[0] if parts else None, date=date,
            authors=[Author(name=" ".join(filter(None, (a.get("given"), a.get("family")))) or a.get("name", ""),
                            orcid=(a.get("ORCID") or "").rsplit("/", 1)[-1] or None,
                            affiliations=[x["name"] for x in a.get("affiliation") or [] if x.get("name")])
                     for a in m.get("author") or []],
            journal=plain((m.get("container-title") or [None])[0]), publisher=m.get("publisher"), volume=m.get("volume"),
            issue=m.get("issue"), pages=m.get("page") or m.get("article-number"), doc_type=m.get("type"),
            abstract=plain(m.get("abstract")), citation_count=m.get("is-referenced-by-count"), notices=notices,
            url=f"https://doi.org/{doi}", sources={self.name: time.time()},
            access=Access(status="open_access", license=lic, via=self.name,
                          evidence="open licence deposited with Crossref") if lic else Access(),
            extra={"crossref_member": m.get("member"), "references": m.get("reference") or [],
                   **({"published_doi": final} if (final := self._published(m)) else {})})

    @staticmethod
    def _published(m: dict) -> str | None:
        """DOI of the article that a preprint record says it became."""
        for r in (m.get("relation") or {}).get("is-preprint-of") or []:
            if r.get("id-type") == "doi" and r.get("id"):
                return r["id"].lower()
        return None

    async def lookup(self, ident: Identifier) -> Paper:
        if ident.kind == "pii":
            data = await self.http.get_json(self.BASE, {"filter": f"alternative-id:{ident.value}", "rows": 1})
            items = data["message"]["items"]
            if not items:
                raise NotFound(f"Crossref has no article with PII {ident.value}", provider=self.name)
            return self.paper(items[0])
        if ident.value in self._batch:
            return self.paper(self._batch[ident.value])
        return self.paper((await self.http.get_json(f"{self.BASE}/{ident.value}"))["message"])

    async def search(self, q: SearchQuery, prefix: str | None = None) -> SearchPage:
        flt = [f"prefix:{prefix}"] if prefix else []
        if q.year_from:
            flt.append(f"from-pub-date:{q.year_from}")
        if q.year_to:
            flt.append(f"until-pub-date:{q.year_to}")
        ignored = []
        if q.doc_type in ("article", "conference", "book"):
            flt.append("type:" + {"article": "journal-article", "conference": "proceedings-article",
                                  "book": "book-chapter"}[q.doc_type])
        elif q.doc_type:
            ignored.append("doc_type")
        if q.open_access_only:
            ignored.append("open_access_only")
        if q.subject:
            ignored.append("subject")
        text = re.sub(r'\b(AND|OR|NOT)\b|["()]', " ", q.query)
        data = (await self.http.get_json(self.BASE, {
            "query.bibliographic": squash(text) or None, "query.title": q.title, "query.author": q.author,
            "query.container-title": q.journal, "filter": ",".join(flt) or None, "rows": q.limit, "select": self.SELECT,
            "offset": q.offset or None}))["message"]
        note = "Crossref ranks by relevance and does not evaluate Boolean operators." if squash(text) != squash(q.query) else None
        return SearchPage(provider=self.name, total=data.get("total-results"),
                          papers=[self.paper(m) for m in data["items"]], ignored_filters=ignored, note=note)


class EuropePMC(Provider):
    """https://europepmc.org/RestfulWebService"""
    name, label = "europepmc", "Europe PMC"
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, citations=True,
                        notes="Life-science coverage. Its own full-text XML endpoint timed out during testing, "
                              "so full text comes from the PMC Cloud dataset instead.")
    windows = [(1, 0.2)]
    accepts = ("doi", "pmid", "pmcid")
    BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"

    def paper(self, r: dict) -> Paper:
        ji = r.get("journalInfo") or {}
        types = (r.get("pubTypeList") or {}).get("pubType") or []
        types = [types] if isinstance(types, str) else types
        ids = {k: v for k, v in {"doi": (r.get("doi") or "").lower(), "pmid": r.get("pmid"),
                                 "pmcid": r.get("pmcid")}.items() if v}
        authors = [Author(name=" ".join(filter(None, (a.get("firstName"), a.get("lastName")))) or a.get("fullName")
                          or a.get("collectiveName") or "",
                          orcid=a["authorId"].get("value") if (a.get("authorId") or {}).get("type") == "ORCID" else None)
                   for a in (r.get("authorList") or {}).get("author") or []]
        oa, lic = r.get("isOpenAccess") == "Y", r.get("license")
        if oa:
            access = Access(status="open_access", license=lic, via=self.name, evidence="Europe PMC open-access flag")
        elif r.get("inPMC") == "Y" or r.get("inEPMC") == "Y":
            access = Access(status="free_to_read", license=lic, via=self.name, evidence="free in PMC, no open-access flag")
        else:
            access = Access()
        low = [t.lower() for t in types]
        notices = [t for t in types if re.search(r"retract|expression of concern|erratum|correction", t, re.I)]
        return Paper(title=(plain(r.get("title")) or "").rstrip("."), ids=ids, authors=authors,
                     year=as_int(r.get("pubYear")) or year_of(r.get("firstPublicationDate")),
                     date=r.get("firstPublicationDate"), journal=(ji.get("journal") or {}).get("title"),
                     volume=ji.get("volume"), issue=ji.get("issue"), pages=r.get("pageInfo"),
                     doc_type="review" if any("review" in t for t in low) else ("preprint" if r.get("source") == "PPR"
                                                                               else "article"),
                     abstract=plain(r.get("abstractText")), keywords=(r.get("keywordList") or {}).get("keyword") or [],
                     citation_count=r.get("citedByCount"), access=access, notices=notices,
                     url=f"https://europepmc.org/article/{r.get('source')}/{r.get('id')}",
                     sources={self.name: time.time()}, extra={"epmc": [r.get("source"), r.get("id")]})

    def __init__(self, settings, pool, shared=None):
        super().__init__(settings, pool, shared)
        self._batch: dict[str, Paper | None] = {}  # None: asked for in a batch and absent

    async def preload(self, dois: list[str]) -> None:
        """Fetch many DOIs in one request; ``lookup`` then answers from memory."""
        todo = [d for d in dict.fromkeys(dois) if d not in self._batch and '"' not in d]
        if len(todo) < 4:
            return
        page = await self._query(" OR ".join(f'DOI:"{d}"' for d in todo), min(1000, 2 * len(todo)))
        if len(self._batch) > 500:
            self._batch.clear()
        self._batch |= dict.fromkeys(todo)
        self._batch |= {p.ids["doi"]: p for p in reversed(page.papers) if p.ids.get("doi") in todo}

    async def _query(self, text: str, limit: int, page: int = 1) -> SearchPage:
        data = await self.http.get_json(f"{self.BASE}/search", {"query": text, "format": "json", "resultType": "core",
                                                                "pageSize": limit, "page": page})
        return SearchPage(provider=self.name, total=data.get("hitCount"),
                          papers=[self.paper(r) for r in data["resultList"]["result"] if r.get("title")])

    async def lookup(self, ident: Identifier) -> Paper:
        if ident.kind == "doi" and ident.value in self._batch:
            if hit := self._batch[ident.value]:
                return hit.model_copy(deep=True)
            raise NotFound(f"Europe PMC has no record for {ident}", provider=self.name)
        term = {"doi": f'DOI:"{ident.value}"', "pmid": f"EXT_ID:{ident.value} AND SRC:MED",
                "pmcid": f"PMCID:{ident.value}"}[ident.kind]
        for p in (await self._query(term, 5)).papers:
            if p.ids.get(ident.kind, "").lower() == ident.value.lower():
                return p
        raise NotFound(f"Europe PMC has no record for {ident}", provider=self.name)

    async def search(self, q: SearchQuery, prefix: str | None = None) -> SearchPage:
        parts = [f"({q.query})"] if q.query else []
        parts += [f"{f}:{quoted(v)}" for f, v in (("TITLE", q.title), ("AUTH", q.author), ("JOURNAL", q.journal),
                                                  ("KW", q.subject)) if v]
        if prefix:
            parts.append(f"DOI:{prefix}*")
        if q.year_from or q.year_to:
            parts.append(f"FIRST_PDATE:[{q.year_from or 1800}-01-01 TO {q.year_to or 2100}-12-31]")
        if q.open_access_only:
            parts.append("OPEN_ACCESS:y")
        ignored = []
        if q.doc_type == "review":
            parts.append("PUB_TYPE:review")
        elif q.doc_type:
            ignored.append("doc_type")
        page = await self._query(" AND ".join(parts), q.limit, q.page)
        page.ignored_filters = ignored
        return page

    async def citations(self, paper: Paper, limit: int, page: int) -> SearchPage:
        ref = paper.extra.get("epmc")
        if not ref:
            ident = next((Identifier(k, paper.ids[k]) for k in self.accepts if paper.ids.get(k)), None)
            if ident is None:
                raise NotFound("no DOI, PMID or PMCID to look up in Europe PMC", provider=self.name)
            ref = (await self.lookup(ident)).extra["epmc"]
        data = await self.http.get_json(f"{self.BASE}/{ref[0]}/{ref[1]}/citations",
                                        {"format": "json", "pageSize": limit, "page": page})
        papers = [Paper(title=(plain(c.get("title")) or "").rstrip("."), year=as_int(c.get("pubYear")),
                        journal=c.get("journalAbbreviation"), citation_count=c.get("citedByCount"),
                        ids={"pmid": c["id"]} if c.get("source") == "MED" else {},
                        authors=[Author(name=n.strip(" .")) for n in (c.get("authorString") or "").split(",") if n.strip(" .")],
                        sources={self.name: time.time()})
                  for c in (data.get("citationList") or {}).get("citation") or []]
        return SearchPage(provider=self.name, total=data.get("hitCount"), papers=papers,
                          note="Counts only citing articles indexed by Europe PMC.")


class PMC(Provider):
    """PMC Cloud dataset: https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/ (articles licensed for text mining)."""
    name, label = "pmc", "PubMed Central"
    caps = Capabilities(full_text=True, references=True, supplementary=True,
                        notes="JATS XML for the open-access subset and author manuscripts.")
    windows = [(5, 1.0)]
    S3 = "https://pmc-oa-opendata.s3.amazonaws.com"
    IDCONV = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"

    async def pmcid(self, paper: Paper) -> str | None:
        if paper.ids.get("pmcid"):
            return paper.ids["pmcid"]
        ident = paper.ids.get("doi") or paper.ids.get("pmid")
        if not ident:
            return None
        data = await self.http.get_json(self.IDCONV, {"ids": ident, "format": "json", "tool": "publisher-research-mcp"})
        return next((r["pmcid"] for r in data.get("records") or [] if r.get("pmcid")), None)

    async def status(self, paper: Paper) -> dict | None:
        pmcid = await self.pmcid(paper)
        if not pmcid:
            return None
        listing = await self.http.request("GET", f"{self.S3}/", params={"list-type": 2, "prefix": f"{pmcid}.",
                                                                        "delimiter": "/"})
        versions = [int(v) for v in re.findall(rf"<Prefix>{pmcid}\.(\d+)/</Prefix>", listing.text)]
        if not versions:
            return {"pmcid": pmcid, "available": False}
        stem = f"{pmcid}.{max(versions)}"
        meta = await self.http.get_json(f"{self.S3}/{stem}/{stem}.json")
        return {"pmcid": pmcid, "available": True, "stem": stem, **meta}

    @staticmethod
    def access_from(st: dict) -> Access:
        lic = st.get("license_code")
        is_open = bool(st.get("is_pmc_openaccess")) or bool(OPEN_LICENSE.search(lic or ""))
        return Access(status="open_access" if is_open else "free_to_read", full_text=True, license=lic, via="pmc",
                      version="accepted" if st.get("is_manuscript") else "published",
                      evidence="in the PMC " + ("open-access subset" if is_open else "author-manuscript dataset"))

    async def check_access(self, paper: Paper) -> Access | None:
        st = await self.status(paper)
        if st is None:
            return None
        if not st["available"]:
            return Access(status="free_to_read", full_text=False, via=self.name,
                          evidence=f"{st['pmcid']} can be read on the PMC website but is not licensed for automated retrieval")
        return self.access_from(st)

    async def full_text(self, paper: Paper) -> Document:
        st = await self.status(paper)
        if st is None:
            raise NotFound("not in PubMed Central", provider=self.name)
        if not st["available"]:
            raise AccessRestricted(f"{st['pmcid']} is in PMC but not in the datasets licensed for automated retrieval",
                                   provider=self.name, action=f"Read it at https://pmc.ncbi.nlm.nih.gov/articles/{st['pmcid']}/")
        r = await self.http.request("GET", f"{self.S3}/{st['stem']}/{st['stem']}.xml")
        doc = parse_jats(r.content, paper_key=paper.key, provider=self.name, access=self.access_from(st),
                         source_url=f"https://pmc.ncbi.nlm.nih.gov/articles/{st['pmcid']}/")
        doc.ids["pmcid"] = st["pmcid"]
        if st.get("is_manuscript"):
            doc.notes.append("Author manuscript: wording and page numbers can differ from the published version.")
        if st.get("is_retracted"):
            doc.notes.append("RETRACTED according to PMC.")
        return doc

    async def pdf(self, paper: Paper) -> tuple[bytes, str, Access]:
        st = await self.status(paper)
        if not st or not st.get("pdf_url"):
            raise NotFound("no PDF in the PMC Cloud dataset", provider=self.name)
        url = f"{self.S3}/{st['stem']}/{st['stem']}.pdf"
        return (await self.http.request("GET", url, ttl=0)).content, url, self.access_from(st)


class Unpaywall(Provider):
    """https://unpaywall.org/products/api - requires an e-mail parameter."""
    name, label = "unpaywall", "Unpaywall"
    caps = Capabilities(full_text=True, notes="Finds legal open copies (publisher or repository PDFs).")
    windows = [(1, 0.2)]
    auth_hosts = ("api.unpaywall.org",)
    # These sites answer automated clients with a block page; requesting them again is pointless and unwelcome.
    BLOCKED = ("mdpi.com", "acm.org", "jmir.org")

    def credentials(self):
        return {}, ({"email": self.settings.contact_email} if self.settings.contact_email else {})

    @property
    def configured(self) -> bool:
        return bool(self.settings.contact_email)

    async def record(self, paper: Paper) -> dict | None:
        if not self.configured:
            raise MissingCredentials("Unpaywall needs a contact e-mail", provider=self.name,
                                     action="Set CONTACT_EMAIL in the server's .env file.")
        if not paper.ids.get("doi"):
            return None
        return await self.http.get_json(f"https://api.unpaywall.org/v2/{paper.ids['doi']}")

    async def check_access(self, paper: Paper) -> Access | None:
        rec = await self.record(paper)
        if rec is None:
            return None
        if not rec.get("is_oa"):
            return Access(status="restricted", full_text=False, via=self.name, evidence="no legal open copy known")
        loc = rec.get("best_oa_location") or {}
        return Access(status="open_access" if loc.get("license") else "free_to_read", license=loc.get("license"), via=self.name,
                      evidence=f"{rec.get('oa_status')} OA; best copy: {loc.get('host_type')} {loc.get('version')}")

    VERSIONS = {"publishedVersion": "published", "acceptedVersion": "accepted"}

    async def preprint_url(self, paper: Paper) -> str | None:
        """A copy from before peer review (or of unstated version), if one is listed."""
        rec = await self.record(paper) or {}
        return next((loc["url_for_pdf"] for loc in rec.get("oa_locations") or []
                     if loc.get("url_for_pdf") and loc.get("version") not in self.VERSIONS), None)

    async def pdf(self, paper: Paper, preprint: bool = False) -> tuple[bytes, str, Access]:
        """Peer-reviewed copies only, published before accepted; with ``preprint`` only the other copies."""
        rec = await self.record(paper)
        locs = [loc for loc in (rec or {}).get("oa_locations") or []
                if loc.get("url_for_pdf") and (loc.get("version") not in self.VERSIONS) == preprint]
        locs.sort(key=lambda loc: loc.get("version") != "publishedVersion")
        tried = []
        for loc in locs[:4]:
            url = re.sub(r"^http://", "https://", loc["url_for_pdf"])
            host = re.sub(r"^https://([^/]+).*", r"\1", url)
            if host.endswith(self.BLOCKED):
                tried.append(f"{host}: blocks automated access")
                continue
            try:
                # One slow repository must not use up the time for the others.
                r = await asyncio.wait_for(self.http.request("GET", url, headers={"Accept": "application/pdf"}, ttl=0,
                                                             untrusted_url=True, retries=0),
                                           max(30.0, self.settings.download_deadline / 3))
            except (TimeoutError, asyncio.TimeoutError):
                tried.append(f"{host}: timed out")
                continue
            except PublisherError as exc:
                tried.append(f"{host}: {exc.message[:120]}")
                continue
            if r.content[:1024].lstrip().startswith(b"%PDF"):
                return r.content, url, Access(
                    status="open_access" if loc.get("license") else "free_to_read", full_text=True, via=self.name,
                    license=loc.get("license"), version=self.VERSIONS.get(loc.get("version"), "preprint"), evidence=f"{loc.get('version')} from {loc.get('host_type')} ({host})")
            tried.append(f"{host}: did not return a PDF")
        raise AccessRestricted(f"no retrievable {'preprint' if preprint else 'peer-reviewed open copy'}: " + ("; ".join(tried) or "none listed by Unpaywall"),
                               provider=self.name)

    async def full_text(self, paper: Paper, preprint: bool = False) -> Document:
        data, url, access = await self.pdf(paper, preprint)
        return parse_pdf(data, paper_key=paper.key, provider=self.name, source_url=url, access=access, title=paper.title)


class ArXiv(Provider):
    """https://info.arxiv.org/help/api/ - used to read arXiv papers found through other providers."""
    name, label = "arxiv", "arXiv"
    caps = Capabilities(metadata=True, abstract=True, full_text=True, notes="Lookup and PDF text by arXiv id.")
    windows = [(1, 3.0)]  # terms of use: one request every three seconds, single connection
    concurrency = 1
    accepts = ("arxiv",)

    async def lookup(self, ident: Identifier) -> Paper:
        r = await self.http.request("GET", "https://export.arxiv.org/api/query", params={"id_list": ident.value})
        e = strip_ns(parse_xml(r.content)).find("entry")
        if e is None or not e.findtext("published"):
            raise NotFound(f"arXiv has no paper {ident.value}", provider=self.name)
        ids = {"arxiv": ident.value}
        published_doi = e.findtext("doi")
        date = e.findtext("published")[:10]
        return Paper(title=squash(e.findtext("title") or ""), ids=ids, year=int(date[:4]), date=date, journal="arXiv",
                     authors=[Author(name=squash(a.findtext("name") or "")) for a in e.findall("author")],
                     abstract=squash(e.findtext("summary") or ""), doc_type="preprint", publisher="arXiv",
                     url=f"https://arxiv.org/abs/{ident.value}", sources={self.name: time.time()},
                     access=Access(status="free_to_read", full_text=True, via=self.name, evidence="arXiv preprint"),
                     extra={"published_doi": clean_doi(published_doi)} if published_doi else {})

    async def pdf(self, paper: Paper) -> tuple[bytes, str, Access]:
        if not paper.ids.get("arxiv"):
            raise NotFound("no arXiv id", provider=self.name)
        url = f"https://arxiv.org/pdf/{paper.ids['arxiv']}"
        r = await self.http.request("GET", url, ttl=0)
        return r.content, url, Access(status="free_to_read", full_text=True, via=self.name, evidence="arXiv preprint",
                                      version="preprint")

    async def full_text(self, paper: Paper) -> Document:
        data, url, access = await self.pdf(paper)
        doc = parse_pdf(data, paper_key=paper.key, provider=self.name, source_url=url, access=access, title=paper.title)
        return doc
