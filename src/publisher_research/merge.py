"""Cross-provider deduplication. A wrong merge corrupts provenance, so doubtful pairs stay separate."""

from __future__ import annotations

from .identifiers import norm_title, title_similarity
from .models import Paper

_STRONG = ("doi", "pmid", "pmcid", "pii", "arxiv", "eid", "ieee")
_ACCESS_RANK = {"open_access": 4, "subscribed": 3, "free_to_read": 2, "restricted": 1, "unknown": 0}


def same_work(a: Paper, b: Paper) -> bool:
    shared = [k for k in _STRONG if a.ids.get(k) and b.ids.get(k)]
    agree = [k for k in shared if a.ids[k].lower() == b.ids[k].lower()]
    if len(agree) < len(shared):
        return False  # any conflicting identifier: preprint vs article, article vs correction
    sim = title_similarity(a.title, b.title)
    if agree:
        return sim >= 0.5 or not a.title or not b.title
    if sim < 0.95 or (a.year and b.year and abs(a.year - b.year) > 1):
        return False
    if {a.doc_type, b.doc_type} & {"preprint"} and a.doc_type != b.doc_type:
        return False
    sa, sb = (norm_title(p.authors[0].surname) if p.authors else "" for p in (a, b))
    # Without agreeing authors, "Editorial" or "Introduction" would match everything.
    return bool(sa and sb and sa == sb) or (not (sa and sb) and len(norm_title(a.title).split()) >= 8)


def merge(a: Paper, b: Paper) -> Paper:
    """Fill gaps in ``a`` from ``b``; keep the richer author list, abstract and access evidence."""
    out = a.model_copy(deep=True)
    for f in ("year", "date", "journal", "publisher", "volume", "issue", "pages", "doc_type", "url"):
        if getattr(out, f) is None:
            setattr(out, f, getattr(b, f))
    out.ids = {**b.ids, **a.ids}
    if len(b.authors) > len(a.authors) or (a.extra.get("authors_incomplete") and b.authors):
        out.authors = b.authors
    if len(b.abstract or "") > len(a.abstract or ""):
        out.abstract = b.abstract
    out.keywords = a.keywords or b.keywords
    counts = [c for c in (a.citation_count, b.citation_count) if c is not None]
    out.citation_count = max(counts) if counts else None
    out.notices = list(dict.fromkeys(a.notices + b.notices))
    if _ACCESS_RANK[b.access.status] > _ACCESS_RANK[a.access.status]:
        out.access = b.access
    out.access.license = out.access.license or a.access.license or b.access.license
    out.sources = {**b.sources, **a.sources}
    out.extra = {**b.extra, **a.extra}
    return out


def fuse(ranked: list[list[Paper]], k: int = 60) -> list[Paper]:
    """Deduplicate and order by reciprocal-rank fusion."""
    groups: list[Paper] = []
    scores: list[float] = []
    index: dict[tuple[str, str], int] = {}
    for papers in ranked:
        for rank, p in enumerate(papers):
            hit = next((index[(i, v.lower())] for i, v in p.ids.items() if (i, v.lower()) in index), None)
            if hit is None or not same_work(groups[hit], p):
                hit = next((i for i, g in enumerate(groups) if same_work(g, p)), None)
            if hit is None:
                groups.append(p)
                scores.append(0.0)
                hit = len(groups) - 1
            else:
                groups[hit] = merge(groups[hit], p)
            scores[hit] += 1 / (k + rank + 1)
            for i, v in groups[hit].ids.items():
                index.setdefault((i, v.lower()), hit)
    return [groups[i] for i in sorted(range(len(groups)), key=lambda i: -scores[i])]
