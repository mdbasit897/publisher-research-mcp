from pathlib import Path

import pytest

from publisher_research.errors import BadResponse, InvalidIdentifier
from publisher_research.identifiers import parse_identifier
from publisher_research.models import Access
from publisher_research.parsing.common import expand_spans, parse_xml, section_kinds
from publisher_research.parsing.elsevier import parse_elsevier
from publisher_research.parsing.jats import parse_jats
from publisher_research.parsing.pdf import parse_pdf

from . import samples

PLOS = Path(__file__).parent / "fixtures" / "plos_pone.0000308.xml"


@pytest.mark.parametrize("raw,expected", [
    ("10.1016/S0140-6736(97)11096-0", "doi:10.1016/s0140-6736(97)11096-0"),
    ("https://doi.org/10.1371/journal.pone.0000308.", "doi:10.1371/journal.pone.0000308"),
    ("https://www.frontiersin.org/articles/10.3389/fpubh.2017.00258/full", "doi:10.3389/fpubh.2017.00258"),
    ("https://www.sciencedirect.com/science/article/pii/S0933365719303951", "pii:S0933365719303951"),
    ("S0933-3657(19)30395-1", "pii:S0933365719303951"),
    ("https://ieeexplore.ieee.org/document/726791", "ieee:726791"),
    ("arXiv:1706.03762v5", "arxiv:1706.03762"), ("10.48550/arXiv.1706.03762", "arxiv:1706.03762"),
    ("https://www.alphaxiv.org/abs/1706.03762", "arxiv:1706.03762"),
    ("pmid: 29034226", "pmid:29034226"), ("pmc5624990", "pmcid:PMC5624990"),
    ("2-s2.0-85077000000", "eid:2-s2.0-85077000000"), ("Attention is all you need", "title:Attention is all you need"),
])
def test_identifiers(raw, expected):
    assert str(parse_identifier(raw)) == expected


@pytest.mark.parametrize("raw", ["", "12345", "doi:nonsense", "foo", "https://example.com/x", "pmid:abc"])
def test_invalid_identifiers(raw):
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)


def test_jats_real_article():
    d = parse_jats(PLOS.read_bytes(), paper_key="k", provider="plos", source_url="u", access=Access())
    assert d.title.startswith("Sharing Detailed Research Data")
    assert [s.title for s in d.sections[:4]] == ["Introduction", "Results", "Discussion", "Materials and Methods"]
    assert next(s for s in d.sections if s.id == "S4.1").kinds == ["methods"]  # inherited from the parent
    assert len(d.references) == 37
    t1 = next(m for m in d.media if m.id == "T1")
    assert "| TOTAL | 85 | 41 (48%) | 44 (52%) |" in t1.content
    assert "→ T1" in "".join(s.text for s in d.sections)


def test_jats_picks_requested_doi_only():
    with pytest.raises(BadResponse):
        parse_jats(b"<response><records><article><front><article-meta><article-id pub-id-type='doi'>10.1/x</article-id>"
                   b"</article-meta></front></article></records></response>",
                   paper_key="k", provider="p", source_url="u", access=Access(), doi="10.1/y")


def test_elsevier_structure():
    d, full = parse_elsevier(samples.elsevier(True), paper_key="k", source_url="u")
    assert full and d.access.status == "subscribed"
    assert [s.title for s in d.sections] == ["1 Introduction", "2 Methods", "2.1 Cohort", "3 Discussion"]
    assert "x^2" in d.sections[1].text and "[→ T1]" in d.sections[1].text
    assert "(a)/(b)" in d.sections[2].text
    assert d.media[0].content.splitlines() == ["| Model | AUC | AUC |", "|---|---|---|", "| A | 0.91 | 0.88 |", "| A | 0.92 | 0.89 |"]
    assert "Boxed answer." in d.sections[3].text and "Theorem 1" in d.sections[3].text
    r = d.references[0]
    assert (r.doi, r.title, r.year) == ("10.1000/abc", "Prior work", "2018") and "Lee" in r.text


def test_elsevier_200_without_body_is_restricted():
    d, full = parse_elsevier(samples.elsevier(False), paper_key="k", source_url="u")
    assert not full and d.access.status == "restricted" and d.access.full_text is False
    assert parse_elsevier(samples.elsevier(True, oa=1), paper_key="k", source_url="u")[0].access.status == "open_access"


def test_xml_attacks_and_entities():
    bomb = b'<!DOCTYPE a [<!ENTITY x "xx"><!ENTITY y "&x;&x;">]><a>&y;</a>'
    with pytest.raises(Exception, match="Entit"):
        parse_xml(bomb)
    assert parse_xml(b"<a>p&nbsp;&lt; 0.05 &beta;</a>").text == "p\xa0< 0.05 β"


def test_section_kinds():
    assert section_kinds("4.2. Limitations of the study") == ["limitations"]
    assert section_kinds("Results and Discussion") == ["results", "discussion"]
    assert section_kinds("Cohort", ["methods"]) == ["methods"]


def test_row_and_column_spans():
    assert expand_spans([[("a", 1, 2), ("b", 2, 1)], [("c", 1, 1), ("d", 1, 1)]]) == [["a", "b", "b"], ["a", "c", "d"]]


def test_landing_page_is_not_a_pdf():
    with pytest.raises(BadResponse):
        parse_pdf(b"<html>please log in</html>", paper_key="k", provider="p", source_url="u", access=Access())
