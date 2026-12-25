"""Open-access publishers.

MDPI, JMIR and ACM have no public article API and their websites reject automated clients, so their
articles are found through Crossref / Europe PMC and read through PMC or Unpaywall. Whether an
individual article is open is always decided per article.
"""

from __future__ import annotations

import re
import time

from ..models import Access, Author, Capabilities, Document, Paper, SearchPage, SearchQuery
from ..parsing.jats import parse_jats
from .base import Provider, quoted, year_of
from .shared import plain

BOOLEAN = re.compile(r"\b(AND|OR|NOT)\b|[A-Z_]+:")


class IndexedPublisher(Provider):
    """A publisher searched through Europe PMC (fast, Boolean) and Crossref (complete, but about ten
    seconds per search and one request at a time)."""
    biomedical: bool = True

    async def search(self, q: SearchQuery) -> SearchPage:
        prefix = self.doi_prefixes[0]
        page = None
        if self.biomedical:
            page = await self.shared.europepmc.search(q, prefix=prefix)
            page.note = "Searched via Europe PMC, which indexes only this publisher's biomedical articles."
        needs_epmc = BOOLEAN.search(q.query) or q.open_access_only or q.doc_type == "review"
        if page is None or ((page.total or 0) < q.limit and not needs_epmc):
            page = await self.shared.crossref.search(q, prefix=prefix)
            page.note = f"Searched via Crossref. {page.note or ''}".strip()
        page.provider = self.name
        return page


class MDPI(IndexedPublisher):
    name, label = "mdpi", "MDPI"
    doi_prefixes, crossref_member = ("10.3390",), "1968"
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, full_text=True, references=True,
                        supplementary=True, notes="Search via Crossref/Europe PMC; full text via PMC when deposited there. "
                                                  "www.mdpi.com rejects automated access.")


class JMIR(IndexedPublisher):
    name, label = "jmir", "JMIR Publications"
    doi_prefixes, crossref_member = ("10.2196",), "1010"
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, full_text=True, references=True,
                        supplementary=True, notes="Search via Crossref/Europe PMC; full text via PMC. "
                                                  "www.jmir.org serves a browser challenge to automated clients.")


class ACM(IndexedPublisher):
    name, label = "acm", "ACM Digital Library"
    doi_prefixes, crossref_member = ("10.1145",), "320"
    biomedical = False
    caps = Capabilities(search=True, metadata=True, abstract=False, full_text=True, references=True,
                        notes="No public API; dl.acm.org rejects automated access. Search via Crossref (few abstracts). "
                              "Full text only when Unpaywall or PMC lists an open copy elsewhere.")


class Frontiers(IndexedPublisher):
    name, label = "frontiers", "Frontiers"
    doi_prefixes, crossref_member = ("10.3389",), "1965"
    windows = [(1, 2.0)]
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, full_text=True, references=True,
                        supplementary=True, notes="Search via Crossref/Europe PMC; JATS XML from frontiersin.org, then PMC.")

    async def full_text(self, paper: Paper) -> Document:
        # /articles/{doi}/full redirects to the journal-specific address, where /xml serves the JATS file.
        page = await self.http.request("HEAD", f"https://www.frontiersin.org/articles/{paper.ids['doi']}/full")
        r = await self.http.request("GET", re.sub(r"/full$", "/xml", page.url), headers={"Accept": "application/xml"})
        doc = parse_jats(r.content, paper_key=paper.key, provider=self.name, source_url=r.url, doi=paper.ids["doi"],
                         access=Access(full_text=True, via=self.name, version="published"))
        _open_from_license(doc)
        return doc

    async def pdf(self, paper: Paper) -> tuple[bytes, str, Access]:
        page = await self.http.request("HEAD", f"https://www.frontiersin.org/articles/{paper.ids['doi']}/full")
        r = await self.http.request("GET", re.sub(r"/full$", "/pdf", page.url), ttl=0)
        return r.content, r.url, Access(status="open_access", full_text=True, via=self.name, version="published",
                                        evidence="publisher's PDF; Frontiers publishes open access")


def _open_from_license(doc: Document) -> None:
    lic = doc.access.license or ""
    is_open = "creativecommons" in lic or re.search(r"creative commons|open[- ]access", lic, re.I)
    doc.access.status = "open_access" if is_open else "free_to_read"
    doc.access.evidence = "licence statement in the article XML" if is_open else "served without login; no open licence found"


class PLOS(Provider):
    """https://api.plos.org/ (Solr) and per-article JATS from journals.plos.org."""
    name, label = "plos", "PLOS (all PLOS journals, including PLOS ONE)"
    doi_prefixes, crossref_member = ("10.1371",), "340"
    windows = [(1, 6.0), (300, 3600.0)]  # documented: 10 per minute, 300 per hour
    # No lookup(): at one request per six seconds it would stall batches, and Crossref and Europe PMC hold the same metadata.
    fulltext_first = False  # robots.txt asks for a 30 s crawl delay; PMC holds the same XML
    caps = Capabilities(search=True, boolean_query=True, metadata=True, abstract=True, full_text=True, references=True,
                        supplementary=True, notes="Official Solr search (limited to 10 requests/minute); JATS XML.")
    BASE = "https://api.plos.org/search"
    FIELDS = ("id,title_display,abstract_primary_display,abstract,author_display,journal,publication_date,article_type,"
              "volume,issue,elocation_id,subject")

    def paper(self, d: dict) -> Paper:
        ab = d.get("abstract_primary_display") or d.get("abstract") or []
        doi, date = d["id"].lower(), (d.get("publication_date") or "")[:10]
        kind = d.get("article_type") or ""
        return Paper(title=plain(d.get("title_display")) or "", ids={"doi": doi}, year=year_of(date), date=date or None,
                     authors=[Author(name=a) for a in d.get("author_display") or []], journal=d.get("journal"),
                     publisher="Public Library of Science", volume=str(d.get("volume") or "") or None,
                     issue=str(d.get("issue") or "") or None, pages=d.get("elocation_id"),
                     doc_type="review" if "review" in kind.lower() else kind.lower() or None,
                     abstract=plain(" ".join(ab) if isinstance(ab, list) else ab), url=f"https://doi.org/{doi}",
                     sources={self.name: time.time()},
                     notices=[kind] if re.search("retraction|correction|concern", kind, re.I) else [],
                     access=Access(status="open_access", full_text=True, via=self.name,
                                   evidence="PLOS publishes all articles open access; see the article XML for its licence"))

    async def _run(self, query: str, fq: list[str], rows: int, start: int = 0) -> SearchPage:
        text = " AND ".join([query, *fq])
        data = await self.http.get_json(self.BASE, {"q": text, "fq": "doc_type:full", "fl": self.FIELDS, "rows": rows,
                                                    "start": start, "wt": "json"})
        res = data["response"]
        return SearchPage(provider=self.name, total=res["numFound"], papers=[self.paper(d) for d in res["docs"]])

    async def search(self, q: SearchQuery) -> SearchPage:
        # 'everything' covers all article text, so bare terms are ANDed to keep results on topic.
        text = q.query if BOOLEAN.search(q.query) else " AND ".join(re.findall(r'"[^"]+"|\S+', q.query))
        fq = [f"{f}:{quoted(v)}" for f, v in (("title", q.title), ("author", q.author), ("journal", q.journal),
                                              ("subject", q.subject)) if v]
        if q.year_from or q.year_to:
            fq.append(f"publication_date:[{q.year_from or 2003}-01-01T00:00:00Z TO {q.year_to or 2100}-12-31T23:59:59Z]")
        ignored = []
        if q.doc_type == "review":
            fq.append('article_type:"Review"')
        elif q.doc_type == "article":
            fq.append('article_type:"Research Article"')
        elif q.doc_type:
            ignored.append("doc_type")
        page = await self._run(f"everything:({text})" if text else "*:*", fq, min(q.limit, 100), q.offset)
        page.ignored_filters = ignored
        return page

    async def full_text(self, paper: Paper) -> Document:
        doi = paper.ids["doi"]
        r = await self.http.request("GET", "https://journals.plos.org/plosone/article/file",
                                    params={"id": doi, "type": "manuscript"})
        doc = parse_jats(r.content, paper_key=paper.key, provider=self.name, doi=doi,
                         access=Access(full_text=True, via=self.name, version="published"),
                         source_url=f"https://journals.plos.org/plosone/article/file?id={doi}&type=manuscript")
        _open_from_license(doc)
        return doc

    async def pdf(self, paper: Paper) -> tuple[bytes, str, Access]:
        r = await self.http.request("GET", "https://journals.plos.org/plosone/article/file",
                                    params={"id": paper.ids["doi"], "type": "printable"}, ttl=0)
        return r.content, f"https://journals.plos.org/plosone/article/file?id={paper.ids['doi']}&type=printable", Access(
            status="open_access", full_text=True, via=self.name, version="published",
            evidence="publisher's PDF; PLOS publishes open access")
