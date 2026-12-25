"""Real requests. Run with: pytest -m live -n 4   (tests for unconfigured providers are skipped)."""

import dataclasses

import pytest

from publisher_research.config import load_settings
from publisher_research.errors import AccessRestricted, AuthFailed, NotFound, PublisherError
from publisher_research.models import SearchQuery
from publisher_research.service import Service

pytestmark = pytest.mark.live
SUBSCRIPTION = "10.1016/j.artmed.2019.101785"  # Artificial Intelligence in Medicine, not open access
CELL_OA = "10.1016/j.dib.2018.11.084"  # Data in Brief, a fully open-access Elsevier journal


@pytest.fixture
async def s(tmp_path):
    # Fresh data folder, so nothing is answered from an earlier cache.
    svc = Service(dataclasses.replace(load_settings(), data_dir=tmp_path))
    yield svc
    await svc.aclose()


def need(s, name):
    if not s.providers[name].configured:
        pytest.skip(f"{name} has no credentials")
    return s.providers[name]


@pytest.mark.parametrize("name", ["plos", "frontiers", "mdpi", "jmir", "acm", "europepmc", "crossref"])
async def test_open_search(s, name):
    r = await s.search(SearchQuery(query="wearable sensors", limit=3, year_from=2018), [name], 100)
    # Count what the provider returned: two records of the same article are merged afterwards.
    assert r["providers"][name]["returned"] == 3 and all(p["year"] >= 2018 for p in r["papers"]), r["providers"]


@pytest.mark.parametrize("doi,sources,minimum", [
    ("10.1371/journal.pone.0000308", ("pmc", "plos"), 15_000), ("10.3389/fpubh.2017.00258", ("frontiers",), 50_000),
    ("10.3390/s17010160", ("pmc",), 50_000), ("10.2196/jmir.1376", ("pmc",), 20_000)])
async def test_open_full_text(s, doi, sources, minimum):
    o = await s.outline(doi, False)
    assert o["provenance"]["source"] in sources and o["chars"] > minimum and o["counts"]["references"] > 20
    assert o["provenance"]["access"]["status"] == "open_access"


async def test_plos_direct_xml(s):
    p, _ = await s.resolve("10.1371/journal.pone.0000308")
    assert (await s.providers["plos"].full_text(p)).access.status == "open_access"


async def test_missing_doi_and_retraction(s):
    with pytest.raises(NotFound):
        await s.resolve("10.1371/journal.pone.9999999")
    p, _ = await s.resolve("10.1016/S0140-6736(97)11096-0")
    assert any("retract" in n.lower() for n in p.notices)


async def test_title_pii_and_arxiv_resolution(s):
    p, _ = await s.resolve("An Overview of Heart Rate Variability Metrics and Norms")
    assert p.ids["doi"] == "10.3389/fpubh.2017.00258"
    assert (await s.resolve("S0933365719303951"))[0].ids["doi"] == SUBSCRIPTION
    assert "Attention" in (await s.resolve("1706.03762"))[0].title


async def test_citations_and_references(s):
    assert (await s.citations("10.3389/fpubh.2017.00258", "europepmc", 5, 1))["total"] > 1000
    assert (await s.references("10.1145/3292500.3330701", 5, 1))["total"] > 20


async def test_pdf_download(s):
    r = await s.download("10.3389/fpubh.2017.00258")
    assert r["bytes"] > 100_000


async def test_elsevier_search_and_subscribed_full_text(s):
    sd = need(s, "sciencedirect")
    page = await sd.search(SearchQuery(query="glucose AND prediction", limit=5, year_from=2020))
    assert len(page.papers) == 5 and all(p.year >= 2020 for p in page.papers)
    o = await s.outline(SUBSCRIPTION, False)
    assert o["provenance"]["access"]["status"] == "subscribed" and o["chars"] > 15_000
    assert len(o["sections"]) > 5 and o["counts"]["references"] > 20


async def test_elsevier_open_access_article(s):
    need(s, "sciencedirect")
    assert (await s.outline(CELL_OA, False))["provenance"]["access"]["status"] == "open_access"


async def test_elsevier_entitlement_and_partial_pdf(s):
    need(s, "sciencedirect")
    acc = (await s.check_access([SUBSCRIPTION]))[0]
    assert acc["status"] == "subscribed" and acc["full_text_retrievable"] == "yes"
    try:  # some agreements include PDFs, others only XML; a one-page PDF must never be saved
        assert (await s.download(SUBSCRIPTION))["bytes"] > 300_000
    except AccessRestricted as exc:
        assert any("first page" in a["message"] for a in exc.attempts)


async def test_scopus(s):
    sc = need(s, "scopus")
    try:
        assert len((await sc.search(SearchQuery(query="glucose prediction", limit=5))).papers) == 5
    except AuthFailed:
        pytest.skip("this key has no Scopus entitlement")


async def test_springer(s):
    sp = need(s, "springer")
    assert (await sp.search(SearchQuery(query="glucose prediction", limit=5))).papers
    if s.settings.springer_oa_key:
        p, _ = await s.resolve("10.1186/s12859-019-3000-1", full=False)
        try:
            assert (await sp.full_text(p)).sections
        except (NotFound, AccessRestricted):
            pytest.skip("article is not in the open-access collection")


@pytest.mark.parametrize("name", ["ieee", "alphaxiv"])
async def test_probe(s, name):
    try:
        assert (await need(s, name).probe())["ok"]
    except PublisherError as exc:
        pytest.fail(str(exc.as_dict()))
