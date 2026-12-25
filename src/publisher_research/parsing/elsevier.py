"""Elsevier full-text XML (``full-text-retrieval-response``)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from ..models import Access, Document, Media, Reference, Section
from .common import expand_spans, markdown_table, mathml, parse_xml, section_kinds, squash, strip_ns, to_int

_FLOATS = {"figure", "table", "e-component"}  # not "textbox": boxes hold article text
_SKIP = {"footnote", "alt-text"}


def _text(el: ET.Element | None, skip: set[str] | frozenset[str] = frozenset()) -> str:
    if el is None:
        return ""
    parts = [el.text or ""]
    for c in el:
        if not isinstance(c.tag, str) or c.tag in skip:
            pass
        elif c.tag == "math":
            parts.append(f" ${mathml(c)}$ ")
        elif c.tag in ("sup", "inf"):
            parts.append(f"{'^' if c.tag == 'sup' else '_'}{_text(c)}")
        elif c.tag in ("para", "simple-para", "list-item", "section-title", "br", "entry", "surname", "given-name",
                       "author", "maintitle", "note-para", "label", "textbox", "textbox-body"):
            parts.append(" " + _text(c, skip) + " ")
        else:
            parts.append(_text(c, skip))
        parts.append(c.tail or "")
    return re.sub(r" ([,.;:)\]])", r"\1", squash("".join(parts)))


def _table(el: ET.Element) -> str | None:
    blocks = []
    for tg in el.iter("tgroup"):
        cols = {c.get("colname"): i for i, c in enumerate(tg.findall("colspec"), 1) if c.get("colname")}
        rows = []
        for row in tg.iter("row"):
            cells = []
            for e in row.findall("entry"):
                a, b = cols.get(e.get("namest")), cols.get(e.get("nameend"))
                cells.append((_text(e), b - a + 1 if a and b else 1, to_int(e.get("morerows"), 0) + 1))
            rows.append(cells)
        blocks.append(markdown_table(expand_spans(rows)))
    notes = [_text(n) for t in ("legend", "table-footnote") for n in el.findall(t)]
    body = "\n\n".join(b for b in blocks if b)
    return (body + ("\n\nNotes: " + " ".join(notes) if notes else "")) or None


def has_body(root: ET.Element) -> bool:
    """True only when article text is present. HTTP 200 alone proves nothing: without entitlement
    the API answers 200 with metadata."""
    return next(root.iter("sections"), None) is not None or bool(_text(next(root.iter("rawtext"), None)))


def parse_elsevier(data: bytes, *, paper_key: str, source_url: str) -> tuple[Document, bool]:
    """Return (document, full_text_present)."""
    root = strip_ns(parse_xml(data))
    core = root.find(".//coredata")
    core = core if core is not None else ET.Element("coredata")

    def field(name: str) -> str | None:
        return _text(core.find(name)) or None

    full = has_body(root)
    is_oa = field("openaccess") in ("1", "true") or field("openaccessArticle") == "true"
    lic = field("openaccessUserLicense")
    if full:
        access = Access(status="open_access" if is_oa else "subscribed", full_text=True, version="published", license=lic, via="sciencedirect",
                        evidence="article body returned; publisher open-access flag is " + ("set" if is_oa else "not set"))
    else:
        access = Access(status="open_access" if is_oa else "restricted", full_text=False, license=lic,
                        via="sciencedirect", evidence="API returned metadata without an article body")
    ids = {k: v for k, v in {"doi": (field("doi") or "").lower(), "eid": field("eid"),
                             "pii": re.sub(r"\W", "", field("pii") or "")}.items() if v}
    doc = Document(paper_key=paper_key, ids=ids, title=field("title") or "", provider="sciencedirect",
                   source_url=source_url, format="elsevier_xml", access=access, abstract=field("description"))
    if not full:
        return doc, False

    order: dict[str, str] = {}  # xml id -> media id
    counts = {"table": 0, "figure": 0, "supplementary": 0}

    def add_media(el: ET.Element) -> None:
        kind = {"figure": "figure", "table": "table"}.get(el.tag, "supplementary")
        counts[kind] += 1
        mid = {"table": "T", "figure": "F", "supplementary": "X"}[kind] + str(counts[kind])
        if el.get("id"):
            order[el.get("id")] = mid
        link = el.find(".//link")
        doc.media.append(Media(id=mid, kind=kind, label=_text(el.find("label")) or None, caption=_text(el.find("caption")),
                               content=_table(el) if kind == "table" else None,
                               url=link.get("locator") if link is not None else None))

    seen: set[int] = set()
    for el in root.iter():
        if el.tag in _FLOATS and id(el) not in seen:
            seen.update(id(x) for x in el.iter())
            add_media(el)

    def blocks(sec: ET.Element) -> list[str]:
        out = []
        for c in sec:
            if c.tag in ("section", "section-title", "label") or not isinstance(c.tag, str):
                continue
            if c.tag in _FLOATS:
                mid = order.get(c.get("id") or "")
                out.append(f"[{_text(c.find('label')) or mid} → {mid}]" if mid else _text(c))
                continue
            text = _text(c, _FLOATS | _SKIP)
            linked = [a.get("refid") for a in c.iter("float-anchor")] + [f.get("id") for f in c.iter() if f.tag in _FLOATS]
            refs = dict.fromkeys(order[i] for i in linked if i in order)
            out.append(text + "".join(f"\n[→ {m}]" for m in refs))
        return [b for b in out if b]

    def walk(sec: ET.Element, sid: str, level: int, inherited: list[str]) -> None:
        label = _text(sec.find("label"))
        name = _text(sec.find("section-title"))
        kinds = section_kinds(name, inherited)
        doc.sections.append(Section(id=sid, title=" ".join(filter(None, (label, name))) or "Untitled section",
                                    level=level, kinds=kinds, text="\n\n".join(blocks(sec))))
        for n, sub in enumerate(sec.findall("section"), 1):
            walk(sub, f"{sid}.{n}", level + 1, kinds)

    n = 0
    boxed = {id(x) for b in root.iter("textbox") for x in b.iter("sections")}  # read as part of the box
    for container in [*(x for x in root.iter("sections") if id(x) not in boxed), *root.iter("appendices")]:
        for sec in container.findall("section"):
            n += 1
            walk(sec, f"S{n}", 1, ["appendix"] if container.tag == "appendices" else [])
        loose = [_text(p, _FLOATS | _SKIP) for p in container.findall("para")]
        if loose:
            n += 1
            doc.sections.append(Section(id=f"S{n}", title="Body", text="\n\n".join(loose)))
    for box in (b for fl in root.iter("floats") for b in fl.findall("textbox")):
        n += 1
        title = " ".join(filter(None, (_text(box.find("label")), _text(box.find("caption"))))) or "Box"
        doc.sections.append(Section(id=f"S{n}", title=title, text=_text(box, _FLOATS | _SKIP | {"caption"})))
    images = [m.id for m in doc.media if m.kind == "table" and not m.content]
    if images:
        doc.notes.append(f"Supplied by the publisher only as images, without data: {', '.join(images)}.")
    for tag in ("data-availability", "acknowledgment", "conflict-of-interest"):
        for el in root.iter(tag):
            title = _text(el.find("section-title")) or tag.replace("-", " ").capitalize()
            n += 1
            doc.sections.append(Section(id=f"S{n}", title=title, kinds=section_kinds(title),
                                        text=_text(el, {"section-title"})))
    if not doc.sections:
        doc.sections.append(Section(id="S1", title="Full text (unstructured)", text=_text(next(root.iter("rawtext"), None))))
        doc.notes.append("Elsevier supplies only unstructured text for this (usually older) article: no section "
                         "boundaries, tables or equations. The PDF may be more reliable.")

    for r in root.iter("bib-reference"):
        host_text = _text(r.find("source-text"))
        ref = r.find("reference")
        other = r.find("other-ref")
        title = _text(next(r.iter("maintitle"), None)) or None
        doi = next((_text(d) for d in r.iter("doi")), None)
        if not host_text and ref is not None:
            names = [_text(a.find("surname")) for a in ref.iter("author")]
            titles = [_text(t) for t in ref.iter("maintitle")]
            host_text = ". ".join(filter(None, [", ".join(names[:3]) + (" et al" if len(names) > 3 else ""), *titles,
                                                " ".join(filter(None, (_text(next(ref.iter(t), None))
                                                                       for t in ("date", "volume-nr", "first-page"))))]))
        doc.references.append(Reference(n=len(doc.references) + 1, label=_text(r.find("label")) or None, title=title,
                                        text=(host_text or _text(other) or _text(r, {"label"}))[:600],
                                        doi=doi.lower() if doi else None,
                                        year=(re.search(r"\d{4}", _text(next(r.iter("date"), None))) or [None])[0]))
    # Supplementary files are listed as objects/attachments, not always as e-components.
    have = {m.url for m in doc.media if m.url}
    for ob in root.iter("object"):
        ref_id = ob.get("ref") or ""
        if ref_id.startswith("mmc") and ref_id not in have:
            have.add(ref_id)
            counts["supplementary"] += 1
            doc.media.append(Media(id=f"X{counts['supplementary']}", kind="supplementary", label=ref_id,
                                   caption=ob.get("mimetype") or ob.get("type") or "", url=(ob.text or "").strip() or None))
    return doc, True
