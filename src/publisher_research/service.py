"""Research operations behind both the MCP tools and the CLI."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
from pathlib import Path
from typing import Any

from . import __version__, export
from .cache import Cache, make_key
from .config import CREDENTIALS, Settings, load_settings
from .errors import (AccessRestricted, AuthFailed, BadResponse, InvalidIdentifier, MissingCredentials, NotFound,
                     PublishedVersionUnavailable, PublisherError,
                     Unavailable)
from .http import FRESH, HttpPool
from .identifiers import Identifier, norm_title, parse_identifier, title_similarity
from .logs import get_logger, setup_logging
from .merge import fuse, merge, same_work
from .models import Access, Document, Paper, Reference, SearchPage, SearchQuery
from .providers import Shared, build
from .providers.base import Provider

log = get_logger("service")


UNCHECKED = "retraction notices were not checked"


def _when(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _drop_empty(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def access_dict(a: Access) -> dict:
    return _drop_empty({"status": a.status, "full_text": a.full_text, "license": a.license, "via": a.via,
                        "version": a.version, "evidence": a.evidence})


def brief(p: Paper, abstract_chars: int = 300) -> dict:
    names = [a.name for a in p.authors]
    ab = p.abstract or ""
    return _drop_empty({
        "id": p.key, "title": p.title, "authors": names[:3] + ([f"+{len(names) - 3} more"] if len(names) > 3 else []),
        "year": p.year, "journal": p.journal, "type": p.doc_type, "ids": {k: v for k, v in p.ids.items() if f"{k}:{v}" != p.key},
        "cited_by": p.citation_count, "access": p.access.status, "NOTICES": p.notices, "sources": sorted(p.sources),
        "abstract": ab[:abstract_chars] + ("…" if len(ab) > abstract_chars else "") if abstract_chars else None})


class Service:
    #: seconds to wait for Crossref before continuing with another source's answer
    CROSSREF_PATIENCE = 12.0

    def __init__(self, settings: Settings | None = None, transport=None, backoff: float = 1.0):
        self.settings = s = settings or load_settings()
        setup_logging(s.log_level, s.data_dir / "server.log")
        self.cache = Cache(s.data_dir / "cache.sqlite")
        self.pool = HttpPool(self.cache, timeout=s.timeout, max_retries=s.max_retries, max_bytes=s.max_download_mb << 20,
                             transport=transport, backoff=backoff)
        self.providers: dict[str, Provider]
        self.shared: Shared
        self.providers, self.shared = build(s, self.pool)
        self._doc_locks: dict[str, asyncio.Lock] = {}

    async def aclose(self) -> None:
        await self.pool.aclose()
        self.cache.close()

    def provider(self, name: str) -> Provider:
        if name not in self.providers:
            raise BadResponse(f"unknown provider {name!r}", action=f"Choose from: {', '.join(self.providers)}.")
        return self.providers[name]

    async def _bounded(self, provider: Provider, coro, seconds: float | None = None) -> Any:
        """One slow provider must not hold up the others."""
        seconds = seconds or self.settings.provider_deadline
        try:
            return await asyncio.wait_for(coro, seconds)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise Unavailable(f"{provider.name} did not answer within {seconds:.0f} s",
                              provider=provider.name, action="Retry later or use other providers.") from exc

    # ------------------------------------------------------------- search
    async def search(self, q: SearchQuery, providers: list[str] | None, abstract_chars: int) -> dict:
        if not (q.query or q.title or q.author):
            raise BadResponse("empty search", action="Pass query, title or author.")
        if providers:
            chosen = [self.provider(n) for n in dict.fromkeys(providers)]
        else:
            # Crossref is left out because the publisher searches already use it.
            chosen = [p for p in self.providers.values() if p.in_default_search and p.configured and p.name != "crossref"
                      and p.refused_until < time.time()]
        results = await asyncio.gather(*(self._bounded(p, p.search(q)) for p in chosen), return_exceptions=True)
        pages: list[SearchPage] = []
        report: dict[str, dict] = {}
        for p, r in zip(chosen, results):
            if isinstance(r, SearchPage):
                pages.append(r)
                report[p.name] = _drop_empty({"total": r.total, "returned": len(r.papers), "ignored_filters": r.ignored_filters,
                                              "note": r.note})
            elif isinstance(r, PublisherError):
                report[p.name] = r.as_dict()
                if p.skip_after_refusal and isinstance(r, AuthFailed):
                    p.refused_until = time.time() + 3600
            elif isinstance(r, Exception):
                log.error("search failed", exc_info=r, extra={"data": {"provider": p.name}})
                report[p.name] = {"error": "internal", "message": type(r).__name__}
            else:
                raise r
        fused = fuse([pg.papers for pg in pages])
        found = sum(len(pg.papers) for pg in pages)
        skipped = [] if providers else [p.name for p in self.providers.values() if p not in chosen and p.name != "crossref"]
        return _drop_empty({"papers": [brief(p, abstract_chars) for p in fused], "unique": len(fused),
                            "duplicates_merged": found - len(fused), "page": q.page, "providers": report,
                            "not_searched": skipped})

    # ----------------------------------------------------------- metadata
    def _owner(self, paper: Paper) -> Provider | None:
        doi = paper.ids.get("doi", "")
        for p in self.providers.values():
            if any(doi.startswith(f"{x}/") for x in p.doi_prefixes):
                return p
        member = str(paper.extra.get("crossref_member") or "")
        for p in self.providers.values():
            if member and p.crossref_member == member:
                return p
        return self.providers["sciencedirect"] if paper.ids.get("pii") else None

    async def _try(self, provider: Provider, ident: Identifier, problems: list[dict]) -> Paper | None:
        try:
            return await self._bounded(provider, provider.lookup(ident))
        except PublisherError as exc:
            problems.append({"provider": provider.name, **exc.as_dict()})
            return None

    async def _by_doi(self, ident: Identifier, problems: list[dict]) -> Paper | None:
        """Prefer Crossref (it carries retraction notices), but do not wait for it indefinitely."""
        s = self.shared
        cr = asyncio.create_task(self._try(s.crossref, ident, problems))
        ep = asyncio.create_task(self._try(s.europepmc, ident, problems))
        try:
            await asyncio.wait({cr}, timeout=self.CROSSREF_PATIENCE)
            if not cr.done() and (other := await ep):
                problems.append({"provider": "crossref", "error": "provider_unavailable", "message":
                                 f"Crossref did not answer within {self.CROSSREF_PATIENCE:.0f} s; {UNCHECKED}"})
                return other
            first, other = await cr, None
            if first is None or ep.done():
                other = await ep
            return merge(first, other) if first and other and same_work(first, other) else first or other
        finally:
            for t in (cr, ep):
                t.cancel()

    async def resolve(self, raw: str, full: bool = True) -> tuple[Paper, list[dict]]:
        """Identify one paper and merge what the relevant sources say about it."""
        ident = parse_identifier(raw)
        problems: list[dict] = []
        s = self.shared
        if ident.kind == "title":
            hit = await self._by_title(ident.value)
            if not hit.ids.get("doi"):
                return hit, problems
            ident = Identifier("doi", hit.ids["doi"])
        if ident.kind == "arxiv":
            return await self._bounded(s.arxiv, s.arxiv.lookup(ident)), problems
        first: Paper | None = None
        if ident.kind in ("pmid", "pmcid"):
            order: list[Provider] = [s.europepmc]
        elif ident.kind == "pii":
            order = [s.crossref, self.providers["sciencedirect"]]
        elif ident.kind == "eid":
            order = [self.providers["scopus" if ident.value.startswith("2") else "sciencedirect"]]
        elif ident.kind == "scopus_id":
            order = [self.providers["scopus"]]
        elif ident.kind == "ieee":
            order = [self.providers["ieee"]]
        else:
            order = []
            first = await self._by_doi(ident, problems)
        for p in order:
            first = await self._try(p, ident, problems)
            if first:
                break
        if first is None:
            worst = next((x for x in problems if x["error"] != "not_found"), None)
            if worst:
                cls = MissingCredentials if worst["error"] == "missing_credentials" else Unavailable
                raise cls(worst["message"], provider=worst["provider"], action=worst.get("action"))
            raise NotFound(f"no record found for {ident}", action="Check the identifier, or search by title.")
        paper = first
        if ident.kind != "doi":
            paper.ids.setdefault(ident.kind, ident.value)
        if full and paper.ids.get("doi"):
            doi = Identifier("doi", paper.ids["doi"])
            owner = self._owner(paper)
            asked = {x["provider"] for x in problems}
            extra: list[Provider] = [p for p in (s.crossref, s.europepmc, owner) if p and p.name not in {*paper.sources, *asked}
                                     and "doi" in p.accepts and p.configured]
            for other in await asyncio.gather(*(self._try(p, doi, problems) for p in extra)):
                if other and same_work(paper, other):
                    paper = merge(paper, other)
        # A source that simply lacks the paper is normal, not a problem to report.
        return paper, [x for x in problems if x["error"] not in ("not_found", "missing_credentials")]

    async def _preload(self, ids: list[str]) -> None:
        """Batches fetch DOIs in one request per source instead of queueing one lookup per paper."""
        dois = []
        for raw in ids:
            try:
                ident = parse_identifier(raw)
            except InvalidIdentifier:
                continue
            if ident.kind == "doi":
                dois.append(ident.value)
        sources = (self.shared.crossref, self.shared.europepmc)
        for r in await asyncio.gather(*(self._bounded(p, p.preload(dois)) for p in sources), return_exceptions=True):
            if isinstance(r, PublisherError):  # single lookups will be tried instead
                log.warning("batch lookup failed", extra={"data": {"reason": r.message}})
            elif isinstance(r, BaseException):
                raise r

    async def _by_title(self, title: str) -> Paper:
        q = SearchQuery(title=title, limit=5)
        pages = await asyncio.gather(*(self._bounded(p, p.search(q)) for p in (self.shared.crossref, self.shared.europepmc)),
                                     return_exceptions=True)
        papers = fuse([p.papers for p in pages if isinstance(p, SearchPage)])
        if not papers:
            raise NotFound("no title match", action="Use search_papers with keywords.")
        best = max(papers, key=lambda p: title_similarity(p.title, title))
        if title_similarity(best.title, title) < 0.93:
            options = "; ".join(f"{p.key} ({p.title[:80]})" for p in papers[:4])
            raise NotFound("no close title match", action=f"Nearest candidates: {options}")
        return best

    async def get_papers(self, ids: list[str], abstract: bool) -> list[dict]:
        async def one(raw: str) -> dict:
            try:
                p, problems = await self.resolve(raw)
            except PublisherError as exc:
                return {"input": raw, **exc.as_dict()}
            d = p.model_dump(exclude={"extra", "authors", "access", "sources", "abstract"}, exclude_none=True)
            d = _drop_empty({"id": p.key, **d, "authors": [a.name for a in p.authors[:25]], "author_count": len(p.authors),
                             "access": access_dict(p.access), "published_version": p.extra.get("published_doi"),
                             "sources": {k: _when(v) for k, v in p.sources.items()}, "source_errors": problems})
            if abstract:
                d["abstract"] = p.abstract or "not available from the sources queried"
            return d if raw in (p.key, p.ids.get("doi")) else {"input": raw, **d}
        await self._preload(ids)
        return await asyncio.gather(*(one(r) for r in ids))

    # ---------------------------------------------------------- full text
    def _routes(self, paper: Paper) -> list[Provider]:
        owner = self._owner(paper)
        routes: list[Provider] = []
        if owner and owner.caps.full_text and type(owner).full_text is not Provider.full_text:
            routes.append(owner)
        if paper.ids.get("doi") or paper.ids.get("pmid") or paper.ids.get("pmcid"):
            routes.insert(0 if owner and not owner.fulltext_first else len(routes), self.shared.pmc)
        if paper.ids.get("doi"):
            routes.append(self.shared.unpaywall)
        return routes

    async def _published_of(self, paper: Paper) -> tuple[Paper | None, bool]:
        """The peer-reviewed article that a preprint became: (article, was the check complete?).

        Authors often do not add the journal DOI to arXiv, so titles are searched as well."""
        if doi := paper.extra.get("published_doi"):
            try:
                return (await self.resolve(f"doi:{doi}", full=False))[0], True
            except PublisherError:
                return Paper(title=paper.title, authors=paper.authors, ids={"doi": doi}), True
        q = SearchQuery(title=paper.title, limit=5)
        sources = (self.shared.crossref, self.shared.europepmc)
        pages = await asyncio.gather(*(self._bounded(p, p.search(q)) for p in sources), return_exceptions=True)
        complete = isinstance(pages[0], SearchPage)  # Europe PMC alone covers only the life sciences
        first = norm_title(paper.authors[0].surname) if paper.authors else ""
        hits = [c for pg in pages if isinstance(pg, SearchPage) for c in pg.papers
                if c.ids.get("doi") and not c.is_preprint and c.authors and norm_title(c.authors[0].surname) == first
                and title_similarity(c.title, paper.title) >= 0.95 and (c.year or 9999) >= (paper.year or 0) - 1]
        return max(hits, key=lambda c: c.citation_count or 0, default=None), complete

    async def _target_paper(self, paper: Paper) -> tuple[Paper, list[str]]:
        """Swap a preprint for its published article when there is one."""
        if not paper.is_preprint:
            return paper, []
        final, complete = await self._published_of(paper)
        if final is None:
            return paper, ["Preprint copy. " + ("No published version was found by DOI. It may still have been peer reviewed at a "
                           "conference that does not issue DOIs, such as ICLR or NeurIPS." if complete else
                           "Whether a published version exists could not be checked, because Crossref did not answer.")]
        final = final.model_copy(deep=True)
        if paper.ids.get("arxiv"):
            final.ids["arxiv"] = paper.ids["arxiv"]
        return final, [f"You asked for a preprint ({paper.key}); this is its published version."]

    async def _best_copy(self, paper: Paper, method: str, allow_preprint: bool, attempts: list[dict]) -> tuple[Provider, Any] | None:
        """Published version first, then a peer-reviewed manuscript, then (only if allowed) a preprint.

        ``method`` is "full_text" or "pdf"."""
        limit = self.settings.download_deadline

        async def fetch(p: Provider, **kw) -> tuple[Any, str | None] | None:
            try:
                got = await self._bounded(p, getattr(p, method)(paper, **kw), limit)
                if method == "pdf":
                    if not got[0][:1024].lstrip().startswith(b"%PDF"):
                        raise BadResponse(f"{p.name} did not return a PDF", provider=p.name)
                    return got, got[2].version
                if not got.sections:
                    raise AccessRestricted("this source has no body text", provider=p.name)
                return got, got.access.version
            except PublisherError as exc:
                attempts.append({"provider": p.name, **exc.as_dict()})
                return None

        manuscript = None
        for p in self._routes(paper):
            if not hasattr(p, method):
                continue
            if res := await fetch(p):
                if res[1] != "accepted":
                    return p, res[0]
                manuscript = manuscript or (p, res[0])
        if manuscript or not (allow_preprint or paper.is_preprint):
            return manuscript
        if paper.ids.get("arxiv") and (res := await fetch(self.shared.arxiv)):
            return self.shared.arxiv, res[0]
        if paper.ids.get("doi") and (res := await fetch(self.shared.unpaywall, preprint=True)):
            return self.shared.unpaywall, res[0]
        return None

    async def _nothing(self, paper: Paper, what: str, attempts: list[dict]) -> PublisherError:
        """Explain a failure, naming a preprint if one exists instead of silently using it."""
        preprint = f"https://arxiv.org/abs/{paper.ids['arxiv']}" if paper.ids.get("arxiv") else None
        if not preprint and not paper.is_preprint and paper.ids.get("doi"):
            try:
                preprint = await self._bounded(self.shared.unpaywall, self.shared.unpaywall.preprint_url(paper))
            except PublisherError:
                pass
        retry = " A source could not be reached, so trying again later may work." if any(
            a["error"] in ("provider_unavailable", "rate_limited") or re.search(r"timed out|HTTP 5\d\d|network error", a["message"])
            for a in attempts) else ""
        if what == "PDF" and any("first page" in a["message"] for a in attempts):
            retry = " Its complete published text is available through get_full_text." + retry
        if preprint and not paper.is_preprint:
            err: PublisherError = PublishedVersionUnavailable(
                f"the published {what} of {paper.key} could not be retrieved; only a preprint is available ({preprint})",
                action=f"Read the published version at https://doi.org/{paper.ids.get('doi')}.{retry} To accept the preprint "
                       "instead, call again with allow_preprint=true, and tell the user it is not the published version.")
        else:
            err = AccessRestricted(f"no {what} available for {paper.key}", action="Metadata and abstract are still available "
                                   f"(get_papers). See 'attempts' for what each source answered.{retry}")
        err.attempts = attempts  # type: ignore[attr-defined]
        return err

    async def document(self, raw: str, refresh: bool = False, allow_preprint: bool | None = None) -> tuple[Document, list[dict]]:
        """``allow_preprint=None`` (reading tools) accepts whatever copy the user already chose to store."""
        ident = parse_identifier(raw)
        lock = self._doc_locks.setdefault(str(ident), asyncio.Lock())
        async with lock:
            alias = make_key("doc-alias", str(ident))
            if not refresh and (hit := self.cache.get(alias)):
                if row := self.cache.get(hit[1].decode()):
                    doc = Document.model_validate_json(row[1])
                    # Stored preprints of published papers, and copies stored before versions were recorded.
                    doubtful = doc.published_doi or (doc.access.version is None and doc.provider in ("arxiv", "unpaywall"))
                    if allow_preprint or not doubtful or (allow_preprint is None and doc.access.version):
                        return doc, []
            attempts: list[dict] = []
            stub = Paper(title="", ids={"doi": ident.value}) if ident.kind == "doi" else None
            lookup = asyncio.create_task(self.resolve(raw, full=False))
            try:
                if stub is None or self._owner(stub) is None:
                    stub = (await lookup)[0]  # metadata is needed to choose the routes
                stub, notes = await self._target_paper(stub)
                found = await self._best_copy(stub, "full_text", bool(allow_preprint), attempts)
                doc: Document | None = found[1] if found else None
                paper, checked = stub, False
                if notes:
                    problems, checked = [], True  # stub already carries the metadata of the chosen version
                elif doc is None or lookup.done():
                    (paper, problems), checked = await lookup, True
                else:
                    try:
                        (paper, problems), checked = await asyncio.wait_for(lookup, self.CROSSREF_PATIENCE), True
                    except (TimeoutError, asyncio.TimeoutError, PublisherError):
                        problems = []
            finally:
                lookup.cancel()
            if doc is not None:
                doc.ids = {**paper.ids, **doc.ids}
                doc.title = doc.title or paper.title
                if doc.access.version == "preprint" and not paper.is_preprint:
                    doc.published_doi = paper.ids.get("doi")
                doc.notes = [f"NOTICE: {n}" for n in paper.notices] + notes + self._version_notes(doc.access, paper) + doc.notes
                if not checked or any(UNCHECKED in x["message"] for x in problems):
                    doc.notes.insert(0, f"Crossref was slow or unavailable, so {UNCHECKED}. Use get_papers later to check.")
                key, ttl = make_key("document", paper.key), self.settings.fulltext_cache_days * 86400
                self.cache.put(key, doc.provider, "document", {}, doc.model_dump_json().encode(), ttl)
                self.cache.put(alias, doc.provider, "alias", {}, key.encode(), ttl)
                return doc, attempts
            raise await self._nothing(paper, "full text", attempts)

    @staticmethod
    def _version_notes(access: Access, paper: Paper) -> list[str]:
        if access.version == "preprint" and not paper.is_preprint:
            return [f"PREPRINT used instead of the published article https://doi.org/{paper.ids.get('doi')}. Text, numbers and "
                    "conclusions can differ."]
        if access.version == "accepted":
            return ["Accepted manuscript: peer reviewed, but without the publisher's final editing and page numbers."]
        return []

    @staticmethod
    def provenance(doc: Document) -> dict:
        return _drop_empty({"id": doc.paper_key, "source": doc.provider, "source_url": doc.source_url, "format": doc.format,
                            "access": access_dict(doc.access), "retrieved_at": _when(doc.retrieved_at), "notes": doc.notes})

    async def outline(self, raw: str, refresh: bool, allow_preprint: bool = False) -> dict:
        doc, attempts = await self.document(raw, refresh, allow_preprint)
        n = {k: sum(m.kind == k for m in doc.media) for k in ("table", "figure", "supplementary")}
        return _drop_empty({
            "title": doc.title, "provenance": self.provenance(doc), "chars": doc.chars,
            "sections": [_drop_empty({"id": s.id, "title": s.title, "kinds": s.kinds, "chars": len(s.text), "page": s.page_start})
                         for s in doc.sections],
            "counts": {**n, "references": len(doc.references)},
            "earlier_attempts": [f"{a['provider']}: {a['message']}" for a in attempts]})

    @staticmethod
    def _select(doc: Document, wanted: str) -> tuple[list, str | None]:
        w = wanted.strip().lower()
        if w == "abstract" and doc.abstract:
            from .models import Section
            return [Section(id="abstract", title="Abstract", kinds=["abstract"], text=doc.abstract)], None
        if exact := [s for s in doc.sections if s.id.lower() == w]:
            root = exact[0]
            return [s for s in doc.sections if s is root or s.id.startswith(root.id + ".")], None
        if by_kind := [s for s in doc.sections if w in s.kinds]:
            return by_kind, None
        if by_title := [s for s in doc.sections if w in s.title.lower()]:
            ids = tuple(s.id for s in by_title)
            return [s for s in doc.sections if s.id in ids or s.id.startswith(tuple(f"{i}." for i in ids))], None
        if w == "limitations":
            out = []
            for s in doc.sections:
                if {"discussion", "conclusion"} & set(s.kinds) or not any(x.kinds for x in doc.sections):
                    paras = [p for p in s.text.split("\n\n") if re.search(r"\blimitation|\bcaveat|shortcoming", p, re.I)]
                    if paras:
                        out.append(s.model_copy(update={"text": "\n\n".join(paras)}))
            return out, "No limitations section: these are paragraphs that mention limitations, selected by keyword."
        return [], None

    async def read(self, raw: str, wanted: list[str], offset: int, max_chars: int) -> dict:
        doc, _ = await self.document(raw)
        picked, notes, missing = [], [], []
        for w in wanted:
            secs, note = self._select(doc, w)
            if not secs:
                missing.append(w)
            elif note:
                notes.append(note)
            picked += [s for s in secs if s not in picked]
        blocks = [f"## [{s.id}] {s.title}" + (f" (p. {s.page_start})" if s.page_start else "") + f"\n{s.text}" for s in picked]
        text = "\n\n".join(blocks)
        end = offset + max_chars
        if end < len(text):  # stop at a paragraph or sentence rather than mid-word
            cut = max(text.rfind("\n", offset, end), text.rfind(". ", offset, end) + 1)
            end = cut if cut > offset + max_chars // 2 else end
        return _drop_empty({"id": doc.paper_key, "source": doc.provider, "access": doc.access.status, "version": doc.access.version,
                            "text": text[offset:end],
                            "next_offset": end if end < len(text) else None, "total_chars": len(text), "notes": notes,
                            "not_found": missing, "available_sections": [f"{s.id} {s.title}" for s in doc.sections] if missing else None})

    async def find(self, raw: str, terms: list[str], limit: int, context: int) -> dict:
        doc, _ = await self.document(raw)
        pats = [re.compile(re.escape(t.strip()).replace(r"\ ", r"\s+"), re.I) for t in terms if t.strip()]
        spots = [(s.id, s.title, s.page_start, s.text) for s in doc.sections]
        spots += [(m.id, m.label or m.id, None, f"{m.caption}\n{m.content or ''}") for m in doc.media]
        hits, total = [], 0
        for sid, title, page, text in spots:
            last = -1
            for m in sorted((m for p in pats for m in p.finditer(text)), key=lambda m: m.start()):
                total += 1
                if m.start() < last or len(hits) >= limit:
                    continue
                a, b = max(0, m.start() - context), min(len(text), m.end() + context)
                last = b
                hits.append(_drop_empty({"section": sid, "title": title, "page": page, "text": text[a:b].strip()}))
        return _drop_empty({"id": doc.paper_key, "source": doc.provider, "version": doc.access.version}) | {
            "matches": total, "passages": hits}

    async def media(self, raw: str, kind: str | None, ids: list[str]) -> dict:
        doc, _ = await self.document(raw)
        want = {i.upper() for i in ids}
        out = []
        for m in doc.media:
            if (want and m.id not in want) or (not want and kind and m.kind != kind):
                continue
            d = m.model_dump(exclude_none=True)
            if not want:  # listing: captions only
                size = len(d.pop("content", "") or "")
                d["caption"] = m.caption[:300]
                if size:
                    d["content_chars"] = size
            out.append(_drop_empty(d))
        res = {"id": doc.paper_key, "source": doc.provider, "items": out}
        if doc.format == "pdf":
            res["note"] = "Tables and figures cannot be separated reliably in PDF text; use find_in_paper or the PDF itself."
        elif doc.provider == "sciencedirect" and (kind == "supplementary" or not kind) and not want:
            sd = self.providers["sciencedirect"]
            try:
                files = await self._bounded(sd, sd.files(Paper(title="", ids=doc.ids)))  # type: ignore[attr-defined]
                res["files"] = [_drop_empty(f) for f in files if "mmc" in str(f.get("ref") or f.get("filename") or "")]
            except PublisherError as exc:
                res["files_error"] = exc.message
        return res

    # --------------------------------------------------- references/citing
    async def references(self, raw: str, limit: int, page: int) -> dict:
        problems = []
        paper, _ = await self.resolve(raw, full=False)
        start = (page - 1) * limit
        refs: list[Reference] = []
        source, total = None, 0
        try:
            doc, _ = await self.document(raw)
            if doc.references:
                refs, total, source = doc.references[start:start + limit], len(doc.references), doc.provider
        except PublisherError as exc:
            problems.append(exc.message)
        if source is None and (deposited := paper.extra.get("references")):
            source, total = "crossref", len(deposited)
            for n, r in enumerate(deposited[start:start + limit], start + 1):
                text = r.get("unstructured") or ". ".join(str(r[k]) for k in ("author", "article-title", "journal-title", "volume-title",
                                                                              "year") if r.get(k))
                refs.append(Reference(n=n, text=text[:600], title=r.get("article-title"), doi=(r.get("DOI") or "").lower() or None,
                                      year=r.get("year")))
        scopus = self.providers["scopus"]
        if source is None and scopus.configured and any(paper.ids.get(k) for k in ("doi", "eid", "pii", "scopus_id")):
            try:
                refs, n = await self._bounded(scopus, scopus.references(paper, limit, page))  # type: ignore[attr-defined]
                source, total = "scopus", n or len(refs)
            except PublisherError as exc:
                problems.append(exc.message)
        if source is None:
            raise NotFound(f"no reference list available for {paper.key}", action="; ".join(problems) or None)
        return _drop_empty({"id": paper.key, "source": source, "total": total, "page": page,
                            "references": [r.model_dump(exclude_none=True) for r in refs]})

    async def citations(self, raw: str, source: str | None, limit: int, page: int) -> dict:
        paper, _ = await self.resolve(raw, full=False)
        order = [self.provider(source)] if source else [p for p in (self.providers["scopus"], self.shared.europepmc) if p.configured]
        errors = {}
        for p in order:
            try:
                res = await self._bounded(p, p.citations(paper, limit, page))
            except PublisherError as exc:
                errors[p.name] = exc.message
                continue
            return _drop_empty({"id": paper.key, "source": p.name, "total": res.total, "page": page, "note": res.note,
                                "crossref_cited_by": paper.citation_count, "citing": [brief(c, 0) for c in res.papers],
                                "errors": errors})
        raise NotFound(f"no citing-article data for {paper.key}", action="; ".join(f"{k}: {v}" for k, v in errors.items()) or None)

    # ------------------------------------------------------------- access
    async def check_access(self, ids: list[str]) -> list[dict]:
        async def route(p: Provider, paper: Paper) -> tuple[str, Access | None, PublisherError | None]:
            try:
                return p.name, await self._bounded(p, p.check_access(paper)), None
            except PublisherError as exc:
                return p.name, None, exc

        async def one(raw: str) -> dict:
            try:
                paper, _ = await self.resolve(raw)
            except PublisherError as exc:
                return {"input": raw, **exc.as_dict()}
            routes, found = {}, [paper.access] if paper.access.status != "unknown" else []
            unanswered = False
            for name, acc, err in await asyncio.gather(*(route(p, paper) for p in self._routes(paper))):
                if acc:
                    found.append(acc)
                    routes[name] = access_dict(acc)
                elif err:
                    routes[name] = {"error": err.message}
                    unanswered |= err.code != "not_found"
            rank = {"open_access": 0, "subscribed": 1, "free_to_read": 2, "restricted": 3, "unknown": 4}
            best = min(found, key=lambda a: rank[a.status], default=Access())
            owner = self._owner(paper)
            if any(a.full_text for a in found):
                verdict = "yes"
            elif unanswered or best.status == "open_access":
                verdict = "unknown: a route could not be checked (see routes); try get_full_text"
            else:
                verdict = "no"
            return _drop_empty({"id": paper.key, "title": paper.title, "status": best.status, "license": best.license,
                                "full_text_retrievable": verdict,
                                "evidence": best.evidence, "publisher": owner.label if owner else paper.publisher, "routes": routes})
        await self._preload(ids)
        return await asyncio.gather(*(one(r) for r in ids))

    # ----------------------------------------------------- download/export
    def _target(self, folder: str, stem: str, ext: str) -> Path:
        out = self.settings.data_dir / folder
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        return out / f"{re.sub(r'[^A-Za-z0-9._-]+', '_', stem).strip('._')[:120]}.{ext}"

    async def download(self, raw: str, allow_preprint: bool = False) -> dict:
        asked, _ = await self.resolve(raw, full=False)
        paper, notes = await self._target_paper(asked)
        attempts: list[dict] = []
        found = await self._best_copy(paper, "pdf", allow_preprint, attempts)
        if found is None:
            raise await self._nothing(paper, "PDF", attempts)
        provider, (data, url, access) = found
        suffix = "" if access.version == "published" else f"-{access.version or 'unknown-version'}"
        path = self._target("pdfs", paper.key.split(":", 1)[1] + suffix, "pdf")
        path.write_bytes(data)
        path.chmod(0o600)
        out = {"id": paper.key, "version": access.version, "notes": notes + self._version_notes(access, paper), "path": str(path),
               "bytes": len(data), "source": provider.name, "source_url": url, "access": access_dict(access),
               "retrieved_at": _when(time.time()), "earlier_attempts": [f"{a['provider']}: {a['message']}" for a in attempts]}
        if access.status == "subscribed":
            out["terms"] = "Licensed to your institution for non-commercial research. Do not redistribute this file."
        return _drop_empty(out)

    async def export(self, ids: list[str], fmt: str, save: bool) -> dict:
        async def one(raw: str):
            try:
                return (await self.resolve(raw))[0]
            except PublisherError as exc:
                return {"input": raw, "error": exc.message}
        await self._preload(ids)
        got = await asyncio.gather(*(one(r) for r in ids))
        papers = [p for p in got if isinstance(p, Paper)]
        render, ext = export.FORMATS[fmt]
        text = render(papers)
        res: dict = {"format": fmt, "exported": len(papers), "failed": [g for g in got if not isinstance(g, Paper)]}
        if save or len(text) > 30_000:
            path = self._target("exports", f"citations-{dt.datetime.now():%Y%m%d-%H%M%S}", ext)
            path.write_text(text, encoding="utf-8")
            res["path"] = str(path)
        else:
            res["text"] = text
        return _drop_empty(res)

    # ------------------------------------------------------------- status
    async def status(self, probe: list[str] | None) -> dict:
        """``probe`` names providers to test live; an empty list tests every configured one."""
        live: dict[str, dict] = {}
        if probe is not None:
            targets = [self.provider(n) for n in probe] or [p for p in self.providers.values() if p.configured]

            async def test(p: Provider) -> None:
                FRESH.set(True)  # gather() runs each test in its own context, so this does not leak
                t0 = time.time()
                try:
                    live[p.name] = await self._bounded(p, p.probe())
                except PublisherError as exc:
                    live[p.name] = {"ok": False, **exc.as_dict()}
                live[p.name]["seconds"] = round(time.time() - t0, 1)
            await asyncio.gather(*(test(p) for p in targets))
        creds = self.settings.credential_status()
        rows = {}
        for p in self.providers.values():
            row = {"label": p.label, "configured": p.configured,
                   "can": [k for k, v in p.caps.model_dump().items() if v is True], "notes": p.caps.notes,
                   "missing": [v for v in CREDENTIALS.get(p.name, ()) if not creds.get(v)], "last_error": p.http.last_error,
                   "live_test": live.get(p.name)}
            if p.http.quota:
                row["quota"] = p.http.quota
            rows[p.name] = _drop_empty(row) | {"configured": p.configured}
        return {"version": __version__, "providers": rows, "credentials_set": creds,
                "supporting": {"pmc": "full text", "unpaywall": "full text" if self.shared.unpaywall.configured
                               else "disabled: set CONTACT_EMAIL", "arxiv": "metadata and PDF text"},
                "cache": self.cache.stats()}

    async def insights(self, raw: str, mode: str, questions: list[str], offset: int = 0, max_chars: int = 12_000) -> dict:
        ident = parse_identifier(raw)
        if ident.kind != "arxiv":
            raise InvalidIdentifier("alphaXiv covers arXiv papers only", action="Pass an arXiv id such as 1706.03762.")
        if mode == "ask" and not questions:
            raise BadResponse("mode 'ask' needs at least one question")
        ax = self.providers["alphaxiv"]
        text = await self._bounded(ax, ax.insights(ident.value, mode, questions))  # type: ignore[attr-defined]
        basis = {"report": "AI-generated summary by alphaXiv: NOT the authors' words. Verify against the paper before citing.",
                 "ask": "Page text extracted from the paper by alphaXiv.", "code": "Links listed by alphaXiv."}[mode]
        return {"id": str(ident), "source": "alphaxiv", "basis": basis, "text": text[offset:offset + max_chars], "total_chars": len(text),
                **({"next_offset": offset + max_chars} if len(text) > offset + max_chars else {})}
