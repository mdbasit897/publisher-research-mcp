import asyncio
import json
import socket
import time

import httpx
import pytest

from publisher_research import export
from publisher_research.errors import AccessRestricted, NotFound, PublishedVersionUnavailable
from publisher_research.merge import fuse, same_work
from publisher_research.models import Author, Paper, SearchQuery

from . import samples
from .conftest import FAKE


def P(title, authors=("Lovelace",), **kw):
    return Paper(title=title, authors=[Author(name=f"Ada {a}") for a in authors], **kw)


def test_dedup_rules():
    a = P("Deep learning for glucose prediction in adults", ids={"doi": "10.1/a"}, year=2020)
    assert same_work(a, P("Deep Learning for Glucose Prediction in Adults.", ids={"eid": "2-s2.0-1"}, year=2020))
    assert not same_work(a, P(a.title, ids={"doi": "10.1/b"}, year=2020))  # conflicting DOI
    assert not same_work(P("Editorial", ("Lee",)), P("Editorial", ("Kim",)))
    assert not same_work(P("Introduction", ()), P("Introduction", ()))
    merged = fuse([[a, P("Other paper about something", ids={"doi": "10.1/z"})],
                   [P(a.title, ("Lovelace", "Byron"), ids={"doi": "10.1/A".lower(), "pmid": "9"}, abstract="text")]])
    assert len(merged) == 2 and merged[0].ids == {"doi": "10.1/a", "pmid": "9"} and merged[0].abstract == "text"
    assert len(merged[0].authors) == 2


def handler_factory(entitled=True, log=None):
    def handler(req):
        if log is not None:
            log.append(req)
        host, path = req.url.host, req.url.path
        if host == "api.crossref.org":
            if "missing" in path:
                return httpx.Response(404)
            return httpx.Response(200, json=samples.crossref())
        if host == "api.elsevier.com" and "/search/sciencedirect" in path:
            show = json.loads(req.content)["display"]
            return httpx.Response(200, json={"resultsFound": 99, "results": [
                {"title": f"Paper number {show['offset'] + i} on a distinct topic", "doi": f"10.1016/x{show['offset'] + i}",
                 "authors": [{"order": 1, "name": f"Author{i}"}], "publicationDate": "2020-01-01", "openAccess": False}
                for i in range(show["show"])]})
        if host == "api.elsevier.com" and "/article/" in path:
            if req.headers["accept"] == "application/json":
                return httpx.Response(200, json={"full-text-retrieval-response": {"coredata": {
                    "prism:doi": "10.1016/j.test.2020.1", "dc:title": "Synthetic article", "openaccess": "0",
                    "dc:creator": [{"$": "Lovelace, Ada"}], "dc:description": "Abstract text."}}})
            return httpx.Response(200, content=samples.elsevier(entitled))
        if host == "pmc.ncbi.nlm.nih.gov":
            return httpx.Response(200, json={"records": []})
        if host == "api.unpaywall.org":
            return httpx.Response(200, json={"is_oa": False, "oa_locations": []})
        if host == "www.ebi.ac.uk":
            return httpx.Response(200, json={"hitCount": 0, "resultList": {"result": []}})
        return httpx.Response(500)
    return handler


DOI = "10.1016/j.test.2020.1"


async def test_subscribed_full_text_flow(make_service):
    calls = []
    s = make_service(handler_factory(True, calls))
    o = await s.outline(DOI, False)
    assert o["provenance"]["access"]["status"] == "subscribed" and o["counts"]["table"] == 1
    m = await s.read(DOI, ["methods"], 0, 5000)
    assert "[S2] 2 Methods" in m["text"] and "[S2.1]" in m["text"] and "Introduction" not in m["text"]
    lim = await s.read(DOI, ["limitations"], 0, 5000)
    assert "small sample" in lim["text"] and "Good results" not in lim["text"] and lim["notes"]
    assert (await s.read(DOI, ["nope"], 0, 5000))["not_found"] == ["nope"]
    assert (await s.find(DOI, ["0.92"], 5, 40))["passages"][0]["section"] == "T1"
    assert "0.92" in (await s.media(DOI, None, ["t1"]))["items"][0]["content"]
    assert (await s.references(DOI, 10, 1))["source"] == "sciencedirect"
    n = len(calls)
    await s.outline(DOI, False)
    assert len(calls) == n  # served from the store


async def test_slow_crossref_does_not_block_and_is_disclosed(make_service, monkeypatch):
    base = handler_factory(True)

    async def handler(req):
        if req.url.host == "api.crossref.org":
            await asyncio.sleep(5)
        if req.url.host == "www.ebi.ac.uk":
            return httpx.Response(200, json={"hitCount": 1, "resultList": {"result": [
                {"id": "1", "source": "MED", "pmid": "1", "doi": DOI, "title": "Synthetic article", "pubYear": "2020"}]}})
        return base(req)
    s = make_service(handler)
    monkeypatch.setattr(s, "CROSSREF_PATIENCE", 0.05)
    t0 = time.time()
    p = (await s.get_papers([DOI], False))[0]
    assert p["year"] == 2020 and "not checked" in p["source_errors"][0]["message"]
    o = await s.outline(DOI, False)
    assert "retraction notices were not checked" in o["provenance"]["notes"][0] and time.time() - t0 < 2


async def test_restricted_is_reported_and_not_cached(make_service):
    s = make_service(handler_factory(False))
    with pytest.raises(AccessRestricted) as e:
        await s.outline(DOI, False)
    assert "sciencedirect" in json.dumps(e.value.attempts)
    acc = (await s.check_access([DOI]))[0]
    assert acc["status"] == "restricted" and acc["full_text_retrievable"] == "no"
    s.pool.client._transport = httpx.MockTransport(handler_factory(True))  # now on the campus network
    assert (await s.outline(DOI, False))["provenance"]["access"]["status"] == "subscribed"


async def test_missing_keys_do_not_break_other_providers(make_service):
    s = make_service(handler_factory(), keys=None)
    acc = (await s.check_access([DOI]))[0]
    assert acc["full_text_retrievable"].startswith("unknown")
    st = await s.status(None)
    assert st["providers"]["ieee"]["missing"] == ["IEEE_API_KEY"] and st["providers"]["plos"]["configured"]
    r = await s.search(SearchQuery(query="x"), ["ieee", "europepmc"], 0)
    assert r["providers"]["ieee"]["error"] == "missing_credentials" and r["providers"]["europepmc"]["total"] == 0


async def test_batch_isolates_failures(make_service):
    s = make_service(handler_factory())
    good, missing, bad = await s.get_papers([DOI, "10.1016/missing", "???"], True)
    assert good["abstract"] == "Abstract text." and missing["error"] == "not_found" and bad["error"] == "invalid_identifier"


async def test_large_batch_uses_one_request_per_source(make_service):
    calls = []

    def handler(req):
        calls.append(req)
        if req.url.host == "api.crossref.org":
            items = [samples.crossref(d.removeprefix("doi:"), f"Title {d}")["message"] for d in req.url.params["filter"].split(",")]
            return httpx.Response(200, json={"message": {"items": items}})
        return httpx.Response(200, json={"hitCount": 0, "resultList": {"result": []}})
    s = make_service(handler, keys=None)
    out = await s.get_papers([f"10.9999/p{i}" for i in range(25)], False)
    assert [p["id"] for p in out] == [f"doi:10.9999/p{i}" for i in range(25)] and len(calls) == 2


@pytest.mark.parametrize("limit,page", [(8, 1), (8, 2), (8, 4), (30, 2), (10, 3)])
async def test_sciencedirect_paging_is_contiguous(make_service, limit, page):
    s = make_service(handler_factory())
    r = await s.providers["sciencedirect"].search(SearchQuery(query="q", limit=limit, page=page))
    start = (page - 1) * limit
    assert [p.ids["doi"] for p in r.papers] == [f"10.1016/x{i}" for i in range(start, start + limit)]


async def test_all_providers_down(make_service):
    s = make_service(lambda r: httpx.Response(500))
    r = await s.search(SearchQuery(query="x"), None, 0)
    assert "papers" not in r and all("error" in v for v in r["providers"].values())
    with pytest.raises(Exception) as e:
        await s.resolve(DOI)
    assert not isinstance(e.value, NotFound)  # an outage must not look like "no such paper"


async def test_keys_reach_only_their_own_provider(make_service):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(500)
    s = make_service(handler)
    await s.search(SearchQuery(query="x"), list(s.providers), 0)
    owner = {"elsevier_api_key": "api.elsevier.com", "elsevier_inst_token": "api.elsevier.com",
             "springer_meta_key": "api.springernature.com", "springer_oa_key": "api.springernature.com",
             "ieee_api_key": "ieeexploreapi.ieee.org", "alphaxiv_api_key": "api.alphaxiv.org"}
    for name, host in owner.items():
        hosts = {r.url.host for r in seen if FAKE[name] in str(r.url) or FAKE[name] in str(list(r.headers.raw))}
        assert hosts <= {host}, name
    assert {r.url.host for r in seen} >= set(owner.values())
    mail = {r.url.host for r in seen if "tester%40example.org" in str(r.url) or "tester@example.org" in str(r.url)}
    assert mail <= {"api.crossref.org", "api.unpaywall.org"}
    log = (s.settings.data_dir / "server.log")
    if log.exists():
        assert not any(v in log.read_text() for v in FAKE.values())


async def test_ieee_against_documented_shape(make_service):
    art = {"doi": "10.1109/5.771073", "title": "T", "article_number": "771073", "access_type": "LOCKED", "content_type": "Journals",
           "publication_year": 1999, "authors": {"authors": [{"full_name": "B B", "author_order": 2}, {"full_name": "A A", "author_order": 1}]},
           "index_terms": {"ieee_terms": {"terms": ["Internet"]}}, "citing_paper_count": 5}
    seen = []

    def handler(req):
        seen.append(req.url.params)
        return httpx.Response(200, json={"total_records": 1, "articles": [art]})
    s = make_service(handler)
    page = await s.providers["ieee"].search(SearchQuery(query="a AND b", year_from=1990, doc_type="article", limit=5, page=2))
    p = page.papers[0]
    assert [a.name for a in p.authors] == ["A A", "B B"] and p.access.status == "restricted" and p.keywords == ["Internet"]
    assert seen[0]["start_record"] == "6" and seen[0]["content_type"] == "Journals"


async def test_springer_keys_and_alphaxiv_stream(make_service):
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.host == "api.alphaxiv.org":
            msg = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text":
                   "1. [ID=1706.03762] **Attention Is All You Need** (https://www.alphaxiv.org/abs/1706.03762). Published 2017-06-12 by "
                   "Google · 9 votes · 36 views: The dominant models..."}]}}
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"event: message\ndata: {json.dumps(msg)}\n\n")
        if "jats" in req.url.path:
            return httpx.Response(200, content=b"<response><records/></response>")
        return httpx.Response(200, json={"result": [{"total": "1"}], "records": [
            {"doi": "10.1007/x", "title": "T", "openaccess": "false", "creators": [{"creator": "A, B"}], "abstract": {"h1": "Abstract", "p": "txt"}}]})
    s = make_service(handler)
    sp = s.providers["springer"]
    p = await sp.lookup(__import__("publisher_research.identifiers", fromlist=["x"]).Identifier("doi", "10.1007/x"))
    with pytest.raises(AccessRestricted):
        await sp.full_text(p)
    assert seen[0].url.params["api_key"] == FAKE["springer_meta_key"] and seen[1].url.params["api_key"] == FAKE["springer_oa_key"]
    ax = await s.providers["alphaxiv"].search(SearchQuery(title="Attention Is All You Need"))
    hit = ax.papers[0]
    assert (hit.ids, hit.year, hit.abstract) == ({"arxiv": "1706.03762"}, 2017, "The dominant models...")


async def test_only_elsevier_uses_the_proxy_and_a_closed_tunnel_is_explained(tmp_path):
    from publisher_research.config import Settings
    from publisher_research.service import Service
    with socket.socket() as free:  # a local port with nothing listening
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    s = Service(Settings(data_dir=tmp_path, lock_dir=tmp_path, elsevier_api_key=FAKE["elsevier_api_key"],
                         elsevier_proxy=f"socks5h://127.0.0.1:{port}"))
    assert [n for n, p in s.providers.items() if p.http.proxied] == ["sciencedirect", "scopus"]
    assert not any(p.http.proxied for p in vars(s.shared).values())
    for _ in range(4):  # never trips the pause, so it recovers as soon as the tunnel opens
        with pytest.raises(Exception, match="cannot connect through the proxy"):
            await s.providers["scopus"].probe()
    await s.aclose()


async def test_one_page_pdf_is_not_saved_as_the_article(make_service):
    def handler(req):
        if req.headers["accept"] == "application/pdf":
            return httpx.Response(200, content=b"%PDF-1.7 page one", headers={
                "X-ELS-Status": "WARNING - Response limited to first page because requestor not entitled to resource"})
        return handler_factory(True)(req)
    s = make_service(handler)
    with pytest.raises(AccessRestricted) as e:
        await s.download(DOI)
    assert any("first page" in a["message"] for a in e.value.attempts) and "get_full_text" in e.value.action and not (s.settings.data_dir / "pdfs").exists()


PUB, ARX = "10.9999/journal.1", "2001.00001"
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>A method for glucose prediction from sensors</title>
<published>2020-01-01T00:00:00Z</published><summary>s</summary><author><name>Ada Lovelace</name></author></entry></feed>"""


def _pdf(text):
    """Smallest valid one-page PDF with some text."""
    stream = f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode()
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, pos = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        pos.append(len(out))
        out += b"%d 0 obj%s\nendobj\n" % (i, o)
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % p for p in pos)
    return out + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % xref


def versions_handler(published_up=True, in_crossref=True, manuscript=False):
    """An article with a published PDF at a repository, a preprint on arXiv, and optionally an accepted manuscript."""
    title = "A method for glucose prediction from sensors"
    record = samples.crossref(PUB, title, "999")["message"]

    def handler(req):
        host, path = req.url.host, req.url.path
        if host == "api.crossref.org":
            if path.endswith(PUB):
                return httpx.Response(200, json={"message": record})
            return httpx.Response(200, json={"message": {"items": [record] if in_crossref else []}})
        if host == "export.arxiv.org":
            return httpx.Response(200, text=ATOM)
        if host == "arxiv.org":
            return httpx.Response(200, content=_pdf("PREPRINT TEXT"))
        if host == "api.unpaywall.org":
            locs = [{"url_for_pdf": f"https://arxiv.org/pdf/{ARX}", "version": "submittedVersion", "host_type": "repository"}]
            if manuscript:
                locs.append({"url_for_pdf": "https://repo.example.org/am.pdf", "version": "acceptedVersion", "host_type": "repository"})
            locs.append({"url_for_pdf": "https://repo.example.org/vor.pdf", "version": "publishedVersion", "host_type": "repository"})
            return httpx.Response(200, json={"is_oa": True, "oa_locations": locs})
        if path == "/am.pdf":
            return httpx.Response(200, content=_pdf("MANUSCRIPT TEXT"))
        if path == "/vor.pdf":
            return httpx.Response(200, content=_pdf("PUBLISHED TEXT")) if published_up else httpx.Response(403)
        if host == "pmc.ncbi.nlm.nih.gov":
            return httpx.Response(200, json={"records": []})
        return httpx.Response(200, json={"hitCount": 0, "resultList": {"result": []}})
    return handler


@pytest.fixture
def no_dns(monkeypatch):
    async def ok(url):
        return None
    monkeypatch.setattr("publisher_research.http.assert_public", ok)


@pytest.mark.parametrize("asked", [PUB, ARX])
async def test_published_version_wins_even_when_the_preprint_is_asked_for(make_service, no_dns, asked):
    s = make_service(versions_handler())
    r = await s.download(asked)
    assert (r["id"], r["version"]) == (f"doi:{PUB}", "published") and r["source_url"].endswith("vor.pdf")
    o = await s.outline(asked, False)
    assert o["provenance"]["access"]["version"] == "published" and "PUBLISHED" in (await s.read(asked, ["S1"], 0, 5000))["text"]


@pytest.mark.parametrize("asked", [PUB, ARX])
async def test_preprint_never_replaces_a_published_paper_silently(make_service, no_dns, asked):
    s = make_service(versions_handler(published_up=False))
    for call in (s.download(asked), s.outline(asked, False)):
        with pytest.raises(PublishedVersionUnavailable) as e:
            await call
        assert "arxiv.org" in e.value.message and PUB in e.value.action and "allow_preprint" in e.value.action
    assert not (s.settings.data_dir / "pdfs").exists()
    r = await s.download(asked, allow_preprint=True)
    assert r["version"] == "preprint" and "preprint" in r["path"] and "instead of the published article" in " ".join(r["notes"])
    await s.outline(asked, False, allow_preprint=True)
    assert (await s.read(asked, ["S1"], 0, 5000))["version"] == "preprint"  # reading what the user accepted works
    with pytest.raises(PublishedVersionUnavailable):
        await s.outline(asked, False)  # but consent is not remembered for a new request
    s.pool.client._transport = httpx.MockTransport(versions_handler())
    assert (await s.outline(asked, False))["provenance"]["access"]["version"] == "published"


async def test_accepted_manuscript_is_used_only_without_the_published_version(make_service, no_dns):
    assert (await make_service(versions_handler(manuscript=True)).download(PUB))["version"] == "published"
    r = await make_service(versions_handler(published_up=False, manuscript=True)).download(PUB)
    assert r["version"] == "accepted" and "Accepted manuscript" in r["notes"][0]


async def test_unpublished_preprint_is_delivered_and_labelled(make_service, no_dns):
    r = await make_service(versions_handler(in_crossref=False)).download(ARX)
    assert r["id"] == f"arxiv:{ARX}" and r["version"] == "preprint" and "No published version was found" in r["notes"][0]


async def test_refused_scopus_leaves_default_searches(make_service):
    s = make_service(lambda r: httpx.Response(403) if "/search/scopus" in r.url.path else handler_factory()(r))
    q = SearchQuery(query="x", limit=5)
    assert (await s.search(q, None, 0))["providers"]["scopus"]["error"] == "auth_failed"
    second = await s.search(q, None, 0)
    assert "scopus" not in second["providers"] and "scopus" in second["not_searched"]
    assert "scopus" in (await s.search(q, ["scopus"], 0))["providers"]  # asking for it still tries


async def test_live_test_ignores_the_cache(make_service):
    s = make_service(handler_factory(True))
    for _ in range(2):
        assert (await s.status(["sciencedirect"]))["providers"]["sciencedirect"]["live_test"]["institutional_full_text"] is True
    await s.outline("10.1016/j.artmed.2019.101785", False)  # now stored locally
    s.pool.client._transport = httpx.MockTransport(lambda r: httpx.Response(403))  # access is gone
    live = (await s.status(["sciencedirect"]))["providers"]["sciencedirect"]["live_test"]
    assert live["ok"] is False
    assert (await s.outline("10.1016/j.artmed.2019.101785", False))["chars"]  # normal reading still uses the store


async def test_unrecognised_network_is_explained(make_service):
    refusal = {"service-error": {"status": {"statusCode": "AUTHENTICATION_ERROR", "statusText":
               "Requestor configuration settings insufficient for access to this resource."}}}
    s = make_service(lambda r: httpx.Response(403, json=refusal) if r.url.host == "api.elsevier.com" else handler_factory()(r))
    live = (await s.status(["sciencedirect"]))["providers"]["sciencedirect"]["live_test"]
    assert "this network is not entitled" in live["message"] and "VPN" in live["action"]
    acc = (await s.check_access([DOI]))[0]
    assert "this network is not entitled" in acc["routes"]["sciencedirect"]["evidence"]


def test_exports():
    p = P("Effects of A & B_1", ids={"doi": "10.1/x"}, year=2020, journal="J", doc_type="article", pages="1-9", notices=["retraction notice"])
    q = p.model_copy(deep=True)
    bib = export.bibtex([p, q])
    assert r"A \& B\_1" in bib and "pages = {1--9}" in bib and "Lovelace, Ada" in bib and "retraction" in bib
    assert "@article{lovelace2020effects," in bib and "@article{lovelace2020effectsa," in bib
    assert export.ris([p]).startswith("TY  - JOUR") and export.ris([p]).rstrip().endswith("ER  -")
    assert json.loads(export.csl([p]))[0]["author"] == [{"family": "Lovelace", "given": "Ada"}]
    assert export._split(Author(name="Webb TL")) == ("Webb", "TL")
