"""JATS / NLM XML (PMC, PLOS, Frontiers, Springer Nature Open Access)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from ..errors import BadResponse
from ..identifiers import clean_doi
from ..models import Access, Document, Media, Reference, Section
from .common import expand_spans, markdown_table, mathml, parse_xml, section_kinds, squash, strip_ns, to_int

_FLOATS = {"fig", "fig-group", "table-wrap", "table-wrap-group", "supplementary-material", "media"}
_BLOCKS = {"p", "disp-formula", "disp-formula-group", "list", "def-list", "disp-quote", "boxed-text", "statement",
           "verse-group", "preformat", "code"}

_SPACED = {"p", "list-item", "title", "break", "def-item", "name", "string-name", "surname", "given-names", "pub-id"}


def _text(el: ET.Element | None, skip: frozenset[str] | set[str] = frozenset()) -> str:
    """Element text with equations kept and nested floats left out."""
    if el is None:
        return ""
    parts: list[str] = [el.text or ""]
    for c in el:
        if not isinstance(c.tag, str) or c.tag in skip:
            pass
        elif c.tag in ("inline-formula", "disp-formula"):
            tex, mml = c.find(".//tex-math"), c.find(".//math")
            if tex is not None and tex.text:
                body = re.sub(r"\\documentclass.*?\\begin\{document\}|\\end\{document\}", "", tex.text, flags=re.S)
                parts.append(f" {squash(body)} ")
            elif mml is not None:
                parts.append(f" ${mathml(mml)}$ ")
            else:
                parts.append(_text(c) or " [formula available only as an image] ")
        elif c.tag == "math":
            parts.append(f" ${mathml(c)}$ ")
        elif c.tag in ("sup", "sub"):
            inner = _text(c)
            parts.append(inner if c.find("xref") is not None or not inner else f"{'^' if c.tag == 'sup' else '_'}{inner}")
        elif c.tag in _SPACED:  # PMC omits the punctuation between these
            parts.append(" " + _text(c, skip) + " ")
        else:
            parts.append(_text(c, skip))
        parts.append(c.tail or "")
    return re.sub(r" ([,.;:)\]])", r"\1", squash("".join(parts)))


def _table(wrap: ET.Element) -> str | None:
    tables = []
    for t in wrap.iter("table"):
        rows = [[(_text(c), to_int(c.get("colspan")), to_int(c.get("rowspan"))) for c in tr if c.tag in ("th", "td")]
                for tr in t.iter("tr")]
        tables.append(markdown_table(expand_spans(rows)))
    foot = _text(wrap.find("table-wrap-foot"))
    body = "\n\n".join(t for t in tables if t)
    return (body + (f"\n\nNotes: {foot}" if foot else "")) or None


def find_article(root: ET.Element, doi: str | None = None) -> ET.Element | None:
    if root.tag == "article":
        return root
    articles = list(root.iter("article"))
    if doi:
        for a in articles:
            if any((i.text or "").strip().lower() == doi for i in a.iterfind(".//article-meta/article-id")):
                return a
        return None
    return articles[0] if articles else None


def license_of(article: ET.Element) -> str | None:
    perm = article.find(".//article-meta/permissions")
    if perm is None:
        return None
    for el in perm.iter():
        for v in (el.get("href"), (el.text or "") if el.tag == "license_ref" else None):
            if v and "creativecommons.org" in v:
                return v.strip()
    lic = perm.find("license")
    return (lic.get("license-type") or _text(lic)[:160] or None) if lic is not None else None


def parse_jats(data: bytes, *, paper_key: str, provider: str, source_url: str, access: Access,
               doi: str | None = None) -> Document:
    art = find_article(strip_ns(parse_xml(data)), doi)
    if art is None:
        raise BadResponse(f"{provider}: response has no matching <article>", provider=provider)
    ids = {}
    for i in art.iterfind(".//article-meta/article-id"):
        kind, val = i.get("pub-id-type"), (i.text or "").strip()
        if kind in ("doi", "pmid") and val:
            ids[kind] = val.lower()
        elif kind in ("pmc", "pmcid", "pmcaid") and val:
            ids["pmcid"] = val if val.upper().startswith("PMC") else f"PMC{val}"
    doc = Document(paper_key=paper_key, ids=ids, title=_text(art.find(".//article-meta/title-group/article-title")),
                   provider=provider, source_url=source_url, format="jats_xml", access=access)
    if doc.access.license is None:
        doc.access.license = license_of(art)
    for ab in art.iterfind("./front/article-meta/abstract"):
        if ab.get("abstract-type") in (None, "", "structured"):
            doc.abstract = "\n".join(filter(None, (
                (f"{_text(s.find('title'))}: " if s.find("title") is not None else "")
                + " ".join(_text(p) for p in s.findall("p")) for s in ab.iter() if s.tag in ("abstract", "sec")))).strip()
            break
    counts = {"table": 0, "figure": 0, "supplementary": 0}

    def add_media(el: ET.Element) -> str:
        if el.tag in ("fig-group", "table-wrap-group"):
            return "\n".join(add_media(c) for c in el if c.tag in ("fig", "table-wrap"))
        kind = {"fig": "figure", "table-wrap": "table"}.get(el.tag, "supplementary")
        counts[kind] += 1
        mid = {"table": "T", "figure": "F", "supplementary": "X"}[kind] + str(counts[kind])
        g = el.find(".//graphic") if kind != "supplementary" else (el.find(".//media") if el.tag != "media" else el)
        href = (g.get("href") if g is not None else None) or el.get("href")
        m = Media(id=mid, kind=kind, label=_text(el.find("label")) or None, url=href,
                  caption=_text(el.find("caption")) or (_text(el, {"label"}) if kind == "supplementary" else ""),
                  content=_table(el) if kind == "table" else None)
        doc.media.append(m)
        return f"[{m.label or m.id}: {m.caption[:120]}{'…' if len(m.caption) > 120 else ''} → {mid}]"

    def blocks(parent: ET.Element) -> list[str]:
        out = []
        for c in parent:
            if c.tag in _FLOATS:
                out.append(add_media(c))
            elif c.tag in _BLOCKS:
                if c.tag == "list":
                    out.append("\n".join(f"- {_text(i, _FLOATS)}" for i in c.findall("list-item")))
                elif c.tag in ("disp-formula", "disp-formula-group"):
                    wrap = ET.Element("w")
                    wrap.append(c)
                    out.append(_text(wrap))
                else:
                    out.append(_text(c, _FLOATS))
                out.extend(add_media(f) for f in c.iter() if f.tag in _FLOATS and f is not c)
        return [b for b in out if b]

    def walk(sec: ET.Element, sid: str, level: int, inherited: list[str]) -> None:
        title = _text(sec.find("title")) or "Untitled section"
        kinds = section_kinds(title, inherited)
        doc.sections.append(Section(id=sid, title=title, level=level, kinds=kinds, text="\n\n".join(blocks(sec))))
        for n, sub in enumerate(sec.findall("sec"), 1):
            walk(sub, f"{sid}.{n}", level + 1, kinds)

    n = 0
    body = art.find("body")
    if body is not None:
        loose = blocks(body)
        if loose:
            n += 1
            doc.sections.append(Section(id=f"S{n}", title="Body", text="\n\n".join(loose)))
        for sec in body.findall("sec"):
            n += 1
            walk(sec, f"S{n}", 1, [])
    back = art.find("back")
    if body is not None and back is not None:
        for sec in [*back.findall("sec"), *back.findall("ack"), *back.findall("app-group/app"), *back.findall("app"),
                    *back.findall("fn-group")]:
            title = _text(sec.find("title")) or {"ack": "Acknowledgments", "app": "Appendix"}.get(sec.tag)
            if title:
                n += 1
                walk(sec, f"S{n}", 1, []) if sec.tag in ("sec", "app") else doc.sections.append(
                    Section(id=f"S{n}", title=title, kinds=section_kinds(title),
                            text="\n\n".join(filter(None, (_text(c) for c in sec if c.tag != "title")))))
    floats = art.find("floats-group")
    if floats is not None:
        for el in floats:
            if el.tag in _FLOATS:
                add_media(el)
    for r in art.iterfind(".//ref-list//ref"):
        cit = next((c for c in r.iter() if c.tag in ("mixed-citation", "element-citation", "citation", "nlm-citation")), r)
        pub = {(p.get("pub-id-type") or ""): (p.text or "").strip() for p in cit.iter("pub-id")}
        dois = [pub.get("doi")] + [e.get("href") for e in cit.iter("ext-link") if "doi" in (e.get("href") or "")]
        doi_val = next((d for d in dois if d and "10." in d), None)
        names = [_text(nm.find("surname")) for nm in cit.iter("name")]
        title = _text(cit.find("article-title")) or None
        text = _text(cit)
        if cit.tag != "mixed-citation" and names:  # element-citation carries no punctuation of its own
            src = " ".join(filter(None, (_text(cit.find(t)) for t in ("source", "volume", "fpage"))))
            text = f"{', '.join(names[:3])}{' et al.' if len(names) > 3 else ''}. {title or ''}. {src}"
        try:
            doi_val = clean_doi(doi_val) if doi_val else None
        except Exception:
            doi_val = None
        doc.references.append(Reference(n=len(doc.references) + 1, label=_text(r.find("label")) or None, text=text[:600],
                                        title=title, doi=doi_val, pmid=pub.get("pmid"),
                                        year=_text(cit.find("year")) or None))
    if body is None:
        doc.notes.append("The XML has no <body>: only metadata, abstract and references are available from this source.")
    return doc
