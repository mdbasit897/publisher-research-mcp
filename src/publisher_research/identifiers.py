"""Identifier parsing and title comparison."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from urllib.parse import parse_qs, unquote, urlsplit

from .errors import InvalidIdentifier

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)
_ARXIV = r"(?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?"
_PII = r"[SB]\d{4}-?\d{3}[\dX]\(?\d{2}\)?\d{5}-?[\dX]"
KINDS = ("doi", "pmid", "pmcid", "pii", "eid", "scopus_id", "arxiv", "ieee", "title")


@dataclass(frozen=True)
class Identifier:
    kind: str
    value: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.value}"


def clean_doi(raw: str) -> str:
    m = DOI_RE.search(unquote(raw))
    if not m:
        raise InvalidIdentifier(f"not a DOI: {raw[:100]!r}", action="A DOI looks like 10.1016/j.cell.2020.01.001.")
    doi = m.group(0).rstrip(".,;:'")
    while doi.endswith((")", "]")) and doi.count("(") + doi.count("[") < doi.count(")") + doi.count("]"):
        doi = doi[:-1]
    return doi.lower()


def clean_pii(raw: str) -> str:
    return re.sub(r"[-()\s]", "", raw).upper()


def _make(kind: str, value: str) -> Identifier:
    v = value.strip()
    if kind == "doi":
        doi = clean_doi(v)
        if m := re.match(r"10\.48550/arxiv\.(.+)", doi):
            return _make("arxiv", m.group(1))
        return Identifier("doi", doi)
    if kind == "arxiv" and re.fullmatch(_ARXIV, v, re.I):
        return Identifier("arxiv", re.sub(r"v\d+$", "", v))
    if kind in ("pmid", "scopus_id", "ieee") and (m := re.fullmatch(r"(?:2-s2\.0-)?(\d{1,13})", v)):
        return Identifier(kind, m.group(1))
    if kind == "pmcid" and (m := re.fullmatch(r"(?:PMC)?(\d+)", v, re.I)):
        return Identifier("pmcid", f"PMC{m.group(1)}")
    if kind == "pii" and re.fullmatch(_PII, v, re.I):
        return Identifier("pii", clean_pii(v))
    if kind == "eid" and re.fullmatch(r"[12]-s2\.0-\w+", v, re.I):
        return Identifier("eid", v)
    if kind == "title" and len(v) >= 8:
        return Identifier("title", v)
    raise InvalidIdentifier(f"invalid {kind}: {value[:100]!r}",
                            action=f"Pass one of: {', '.join(KINDS)} (e.g. 'doi:10.1371/journal.pone.0000308').")


def parse_identifier(raw: str) -> Identifier:
    """Accept a bare id, ``kind:value``, or a publisher URL. Anything else must say ``title:``."""
    s = (raw or "").strip().strip("\"'")
    if not s:
        raise InvalidIdentifier("empty identifier")
    if re.match(r"https?://", s, re.I):
        u = urlsplit(s)
        host, path = (u.hostname or "").lower(), unquote(u.path)
        if host.endswith(("arxiv.org", "alphaxiv.org")) and (m := re.search(rf"/({_ARXIV})", path, re.I)):
            return _make("arxiv", m.group(1))
        if host.endswith("sciencedirect.com") and (m := re.search(r"/pii/(\w+)", path)):
            return _make("pii", m.group(1))
        if host.endswith("ieeexplore.ieee.org") and (m := re.search(r"/document/(\d+)", path)):
            return _make("ieee", m.group(1))
        if host.endswith("scopus.com") and (eid := parse_qs(u.query).get("eid")):
            return _make("eid", eid[0])
        if m := re.search(r"PMC\d+", path, re.I):
            return _make("pmcid", m.group(0))
        if host.startswith("pubmed.") and (m := re.search(r"/(\d+)", path)):
            return _make("pmid", m.group(1))
        if m := DOI_RE.search(unquote(s)):
            # drop view suffixes that publishers append to the DOI in article URLs
            return _make("doi", re.sub(r"/(full|pdf|xml|abstract|epdf|html|meta)(/.*)?$", "", m.group(0).split("?")[0]
                                       .split("&")[0], flags=re.I))
        raise InvalidIdentifier(f"no known identifier in URL {s[:120]}", action="Pass the DOI instead.")
    if m := re.match(r"(doi|pmid|pmcid|pii|eid|scopus_id|arxiv|ieee|title)\s*:\s*(.+)$", s, re.I | re.S):
        return _make(m.group(1).lower(), m.group(2))
    if s.lower().startswith("10."):
        return _make("doi", s)
    for kind, pat in (("pmcid", r"PMC\d+"), ("eid", r"[12]-s2\.0-\w+"), ("pii", _PII), ("arxiv", _ARXIV)):
        if re.fullmatch(pat, s, re.I):
            return _make(kind, s)
    if s.isdigit():
        raise InvalidIdentifier(f"ambiguous number {s}", action="Prefix it: 'pmid:…', 'scopus_id:…' or 'ieee:…'.")
    if len(s.split()) >= 3:
        return _make("title", s)
    raise InvalidIdentifier(f"unrecognised identifier: {s[:100]!r}",
                            action="Use a DOI, 'pmid:…', PMCID, PII, EID, arXiv id, 'ieee:…', URL, or 'title:…'.")


def norm_title(title: str | None) -> str:
    t = unicodedata.normalize("NFKD", re.sub(r"<[^>]+>", " ", title or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"\w+", t))


def title_similarity(a: str | None, b: str | None) -> float:
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return 0.0
    return 1.0 if na == nb else SequenceMatcher(None, na, nb).ratio()
