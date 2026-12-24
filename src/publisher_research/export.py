"""Citation export: BibTeX, RIS, CSL-JSON and plain JSON."""

from __future__ import annotations

import json
import re
import unicodedata

from .models import Author, Paper

_TEX = {"&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}", "\\": r"\textbackslash{}"}


def _tex(s: str) -> str:
    return "".join(_TEX.get(c, c) for c in s)


def _split(a: Author) -> tuple[str, str]:
    """(family, given)"""
    if "," in a.name:
        fam, giv = a.name.split(",", 1)
        return fam.strip(), giv.strip()
    fam = a.surname
    giv = a.name.removeprefix(fam).strip() if a.name.startswith(fam) else a.name.removesuffix(fam).strip()
    return fam, giv


def _kind(p: Paper) -> str:
    t = (p.doc_type or "").lower()
    if "preprint" in t:
        return "preprint"
    if "proceeding" in t or "conference" in t:
        return "conference"
    if "chapter" in t:
        return "chapter"
    if t in ("book", "monograph", "edited-book"):
        return "book"
    return "article" if p.journal else "other"


def _keys(papers: list[Paper]) -> list[str]:
    out: list[str] = []
    for p in papers:
        fam = _split(p.authors[0])[0] if p.authors else "anon"
        fam = re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", fam).lower()) or "anon"
        word = next((w for w in re.findall(r"[a-z]+", p.title.lower()) if len(w) > 3), "paper")
        base = key = f"{fam}{p.year or 'nd'}{word}"
        n = 0
        while key in out:
            n += 1
            key = f"{base}{chr(96 + n)}" if n <= 26 else f"{base}{n}"
        out.append(key)
    return out


def bibtex(papers: list[Paper]) -> str:
    out = []
    for p, key in zip(papers, _keys(papers)):
        kind = _kind(p)
        f = {"title": "{" + _tex(p.title) + "}",
             "author": " and ".join(", ".join(filter(None, map(_tex, _split(a)))) for a in p.authors),
             "year": str(p.year or ""), ("booktitle" if kind in ("conference", "chapter") else "journal"): _tex(p.journal or ""),
             "volume": p.volume, "number": p.issue, "pages": (p.pages or "").replace("-", "--") or None,
             "publisher": _tex(p.publisher or ""), "doi": p.ids.get("doi"), "url": p.url}
        if p.ids.get("arxiv"):
            f |= {"eprint": p.ids["arxiv"], "archiveprefix": "arXiv"}
        if p.notices:
            f["note"] = _tex("; ".join(p.notices))
        entry = {"conference": "inproceedings", "chapter": "incollection", "book": "book", "article": "article"}.get(kind, "misc")
        out.append(f"@{entry}{{{key},\n" + ",\n".join(f"  {k} = {{{v}}}" for k, v in f.items() if v) + "\n}")
    return "\n\n".join(out) + "\n"


def ris(papers: list[Paper]) -> str:
    out = []
    for p in papers:
        pages = (p.pages or "").split("-", 1)
        rows = [("TY", {"conference": "CPAPER", "chapter": "CHAP", "book": "BOOK", "article": "JOUR"}.get(_kind(p), "GEN")),
                ("TI", p.title), *(("AU", ", ".join(filter(None, _split(a)))) for a in p.authors), ("PY", p.year),
                ("DA", (p.date or "").replace("-", "/")), ("T2", p.journal), ("VL", p.volume), ("IS", p.issue),
                ("SP", pages[0]), ("EP", pages[1] if len(pages) > 1 else None), ("PB", p.publisher),
                ("DO", p.ids.get("doi")), ("UR", p.url), ("AB", p.abstract), *(("KW", k) for k in p.keywords),
                *(("N1", n) for n in p.notices)]
        out.append("\n".join(f"{t}  - {v}" for t, v in rows if v) + "\nER  - \n")
    return "\n".join(out)


def csl(papers: list[Paper]) -> str:
    items = []
    for p, key in zip(papers, _keys(papers)):
        parts = [int(x) for x in re.findall(r"\d+", p.date or "")[:3]] if re.match(r"\d{4}(-|$)", p.date or "") else []
        item = {"id": key, "type": {"conference": "paper-conference", "chapter": "chapter", "book": "book",
                                    "article": "article-journal"}.get(_kind(p), "article"),
                "title": p.title, "author": [dict(zip(("family", "given"), _split(a))) for a in p.authors],
                "issued": {"date-parts": [parts or [p.year]]} if parts or p.year else None, "container-title": p.journal,
                "volume": p.volume, "issue": p.issue, "page": p.pages, "publisher": p.publisher, "DOI": p.ids.get("doi"),
                "PMID": p.ids.get("pmid"), "PMCID": p.ids.get("pmcid"), "URL": p.url, "abstract": p.abstract,
                "note": "; ".join(p.notices) or None}
        items.append({k: v for k, v in item.items() if v})
    return json.dumps(items, ensure_ascii=False, indent=1)


def plain_json(papers: list[Paper]) -> str:
    return json.dumps([p.model_dump(exclude={"extra"}, exclude_none=True) for p in papers], ensure_ascii=False, indent=1)


FORMATS = {"bibtex": (bibtex, "bib"), "ris": (ris, "ris"), "csl-json": (csl, "csl.json"), "json": (plain_json, "json")}
