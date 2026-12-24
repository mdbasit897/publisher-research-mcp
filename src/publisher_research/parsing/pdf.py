"""PDF text extraction with page numbers. Headings are detected heuristically."""

from __future__ import annotations

import io
import re

from pypdf import PdfReader

from ..errors import BadResponse
from ..models import Access, Document, Section
from .common import section_kinds

_CANON = re.compile(
    r"^(abstract|introduction|background|related work|(materials and )?methods?|methodology|experiments?|"
    r"(experimental )?(results|evaluation|setup)( and discussion)?|discussion( and conclusions?)?|limitations?|"
    r"conclusions?( and future work)?|acknowledge?ments?|references|bibliography|appendix( [a-z])?|"
    r"data availability( statement)?|funding|ethics statement)$", re.I)
_NUM = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,2}|[IVX]{1,4}|[A-H])\.?\s+([A-Z][^\n]{2,80})$")


def _heading(line: str) -> int:
    """Heading level, or 0."""
    s = line.strip()
    if _CANON.match(s.rstrip(".:")):
        return 1
    m = _NUM.match(s)
    if not m or s.endswith((".", ",", ";")) or re.search(r"\d{3,}|[=<>%@]", m.group(2)):
        return 0
    words = m.group(2).split()
    if _CANON.match(m.group(2)) or (m.group(1)[0].isdigit() and len(words) <= 10
                                    and sum(w[0].isupper() for w in words) >= max(1, len(words) // 2)):
        return m.group(1).count(".") + 1
    return 0


def parse_pdf(data: bytes, *, paper_key: str, provider: str, source_url: str, access: Access,
              title: str = "") -> Document:
    if not data[:1024].lstrip().startswith(b"%PDF"):
        raise BadResponse(f"{provider}: expected a PDF but received something else (often a landing page)")
    try:
        pages = [p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages]
    except Exception as exc:
        raise BadResponse(f"{provider}: unreadable PDF ({type(exc).__name__})") from exc
    doc = Document(paper_key=paper_key, title=title, provider=provider, source_url=source_url, format="pdf",
                   access=access, notes=["Section boundaries are heuristic; pages are PDF page numbers. Tables and "
                                         "equations from PDF text can be garbled: check important values in the PDF."])
    cur, buf = Section(id="S1", title="Front matter", page_start=1), []

    def flush(page: int) -> None:
        cur.text = re.sub(r"(?<![.!?:])\n(?=[a-z(])", " ", "\n".join(buf)).strip()
        cur.page_end = page
        if cur.text:
            doc.sections.append(cur)

    kinds: list[str] = []
    for num, text in enumerate(pages, 1):
        text = re.sub(r"(\w)-\n(\w)", r"\1\2", text.replace("\u00ad", ""))
        for line in text.split("\n"):
            level = _heading(line)
            if level:
                flush(num)
                kinds = section_kinds(line.strip(), kinds if level > 1 else [])
                cur = Section(id=f"S{len(doc.sections) + 1}", title=line.strip(), level=level, kinds=kinds, page_start=num)
                buf = []
            else:
                buf.append(line)
    flush(len(pages))
    if doc.chars < 500:
        doc.notes.append("Very little text extracted: the PDF is probably scanned.")
    return doc
