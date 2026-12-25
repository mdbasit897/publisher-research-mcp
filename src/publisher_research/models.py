"""Validated data models shared by adapters, service and tools."""

from __future__ import annotations

import re
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

AccessStatus = Literal[
    "open_access",   # open licence or publisher/PMC open-access flag for this article
    "free_to_read",  # readable without subscription, but no open licence was found
    "subscribed",    # full text delivered because of the institution's entitlement
    "restricted",    # record exists; full text not available to this caller
    "unknown",
]


#: published = version of record; accepted = peer-reviewed author manuscript; preprint = before peer review
Version = Literal["published", "accepted", "preprint"]


class Access(BaseModel):
    """Access to ONE article, with the evidence for the classification."""
    status: AccessStatus = "unknown"
    full_text: bool | None = None  # can this server retrieve the full text?
    license: str | None = None
    via: str | None = None  # route that supplied the evidence
    evidence: str | None = None
    version: Version | None = None  # of the copy that was delivered
    checked_at: float = Field(default_factory=time.time)


class Author(BaseModel):
    name: str
    orcid: str | None = None
    affiliations: list[str] = []

    @property
    def surname(self) -> str:
        if "," in self.name:
            return self.name.split(",")[0].strip()
        parts = self.name.split()
        # "Webb TL" (PubMed style) puts the surname first
        if len(parts) > 1 and parts[-1].isupper() and len(parts[-1]) <= 3 and "." not in parts[-1]:
            return " ".join(parts[:-1])
        return parts[-1] if parts else ""


class Paper(BaseModel):
    title: str
    ids: dict[str, str] = {}  # doi, pmid, pmcid, pii, eid, scopus_id, arxiv, ieee
    authors: list[Author] = []
    year: int | None = None
    date: str | None = None
    journal: str | None = None
    publisher: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    doc_type: str | None = None
    abstract: str | None = None
    keywords: list[str] = []
    citation_count: int | None = None
    access: Access = Field(default_factory=Access)
    notices: list[str] = []  # retraction, correction, expression of concern
    url: str | None = None
    sources: dict[str, float] = {}  # provider -> retrieval time
    extra: dict[str, Any] = {}

    def model_post_init(self, _ctx: Any) -> None:
        # Publishers often mark a retraction only in the title.
        if re.match(r"\W*(retracted|withdrawn|retraction|expression of concern)\b", self.title, re.I) and not self.notices:
            self.notices = [f"title is marked: {self.title[:60]}"]

    @property
    def is_preprint(self) -> bool:
        return (self.doc_type or "") in ("preprint", "posted-content") or not (set(self.ids) - {"arxiv"}) and "arxiv" in self.ids

    @property
    def key(self) -> str:
        for k in ("doi", "arxiv", "pmcid", "pmid", "pii", "eid", "ieee"):
            if self.ids.get(k):
                return f"{k}:{self.ids[k]}"
        return f"title:{self.title}"


class SearchQuery(BaseModel):
    query: str = ""
    title: str | None = None
    author: str | None = None
    journal: str | None = None
    subject: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    doc_type: Literal["article", "review", "conference", "book"] | None = None
    open_access_only: bool = False
    limit: int = 10
    page: int = 1

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.limit


class SearchPage(BaseModel):
    provider: str
    total: int | None = None
    papers: list[Paper] = []
    ignored_filters: list[str] = []  # filters this provider cannot apply
    note: str | None = None


class Section(BaseModel):
    id: str  # S1, S2.1, ... stable within one retrieved document
    title: str
    level: int = 1
    kinds: list[str] = []  # introduction, methods, results, discussion, limitations, ...
    text: str = ""
    page_start: int | None = None
    page_end: int | None = None


class Reference(BaseModel):
    n: int
    label: str | None = None
    text: str = ""
    title: str | None = None
    doi: str | None = None
    pmid: str | None = None
    year: str | None = None


class Media(BaseModel):
    id: str  # T1, F1, X1
    kind: Literal["table", "figure", "supplementary"]
    label: str | None = None
    caption: str = ""
    content: str | None = None  # tables as Markdown
    url: str | None = None


class Document(BaseModel):
    """Parsed full text plus where, when and under what terms it was obtained."""
    paper_key: str
    ids: dict[str, str] = {}
    title: str = ""
    provider: str
    source_url: str
    format: Literal["elsevier_xml", "jats_xml", "pdf"]
    access: Access
    retrieved_at: float = Field(default_factory=time.time)
    abstract: str | None = None
    sections: list[Section] = []
    references: list[Reference] = []
    media: list[Media] = []
    notes: list[str] = []
    published_doi: str | None = None  # set when this is a preprint standing in for a published article

    @property
    def chars(self) -> int:
        return sum(len(s.text) for s in self.sections)


class Capabilities(BaseModel):
    search: bool = False
    boolean_query: bool = False
    metadata: bool = False
    abstract: bool = False
    full_text: bool = False
    references: bool = False
    citations: bool = False
    supplementary: bool = False
    notes: str = ""
