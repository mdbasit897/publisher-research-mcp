"""Shared XML helpers, section classification and table rendering."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable

from defusedxml.ElementTree import fromstring

from ..errors import BadResponse

KIND_PATTERNS = [
    ("abstract", r"^(structured )?abstract$|^summary$"),
    ("limitations", r"limitation"),
    ("introduction", r"^introduction|^background( and (aims?|objectives?|significance))?$|^objectives?$|^aims?$"),
    ("related_work", r"related work|literature review|previous (work|studies)|state of the art"),
    ("methods", r"method|materials|experimental (setup|section|design|procedures?)|study design|participants|"
                r"data (collection|sources?|analysis|extraction)|statistical analys|search strategy|"
                r"eligibility criteria|implementation details|datasets?$|proposed (approach|model|framework)"),
    ("results", r"result|findings|^experiments?$|evaluation$|ablation"),
    ("discussion", r"discussion|comparison with prior|principal (results|findings)|implications"),
    ("conclusion", r"conclusion|concluding|future (work|directions|research)"),
    ("data_availability", r"(data|code|materials?|software).{0,25}availab|availability of"),
    ("ethics", r"ethic|informed consent|institutional review"),
    ("funding", r"funding|financial (support|disclosure)|acknowledge?ment"),
    ("conflicts", r"conflicts? of interest|competing interest|declaration of"),
    ("appendix", r"^appendi|supplementa|supporting information"),
    ("references", r"^references$|^bibliography$"),
]


def section_kinds(title: str, inherited: list[str] | None = None) -> list[str]:
    t = re.sub(r"^[\dIVXA-H]{1,4}(\.\d+)*[.)]?\s+", "", title).strip().lower()
    kinds = [k for k, pat in KIND_PATTERNS if re.search(pat, t)]
    if "limitations" in kinds:
        return kinds
    return kinds or [k for k in inherited or [] if k != "limitations"]


def parse_xml(data: bytes) -> ET.Element:
    """Parse untrusted XML: no external entities, no entity definitions."""
    try:
        return fromstring(data)
    except ET.ParseError:
        # Named HTML entities (&nbsp;) are undefined without the external DTD.
        text = data.decode("utf-8", errors="replace")
        fixed = re.sub(r"&(?!(?:amp|lt|gt|quot|apos);)([A-Za-z][A-Za-z0-9]{1,31});",
                       lambda m: html.unescape(m.group(0)) if html.unescape(m.group(0)) != m.group(0) else " ", text)
        try:
            return fromstring(fixed.encode())
        except ET.ParseError as exc:
            raise BadResponse(f"malformed XML ({exc})") from exc


def strip_ns(root: ET.Element) -> ET.Element:
    """Drop namespaces from tags and attributes so parsers can use plain local names."""
    for el in root.iter():
        if isinstance(el.tag, str):
            el.tag = el.tag.rsplit("}", 1)[-1]
        for k in [k for k in el.attrib if "}" in k]:
            el.attrib.setdefault(k.rsplit("}", 1)[-1], el.attrib[k])
    return root


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def mathml(el: ET.Element) -> str:
    """Readable linear form of MathML; keeps fractions, scripts and roots unambiguous."""
    tex = el.find(".//annotation[@encoding='application/x-tex']")
    if tex is not None and tex.text:
        return squash(tex.text)
    kids = [mathml(c) for c in el if isinstance(c.tag, str) and c.tag not in ("annotation", "annotation-xml")]
    tag = el.tag
    if tag == "mfrac" and len(kids) == 2:
        return f"({kids[0]})/({kids[1]})"
    if tag in ("msup", "mover") and len(kids) == 2:
        return f"{kids[0]}^{{{kids[1]}}}"
    if tag in ("msub", "munder") and len(kids) == 2:
        return f"{kids[0]}_{{{kids[1]}}}"
    if tag in ("msubsup", "munderover") and len(kids) == 3:
        return f"{kids[0]}_{{{kids[1]}}}^{{{kids[2]}}}"
    if tag == "msqrt":
        return f"sqrt({' '.join(kids)})"
    if tag == "mroot" and len(kids) == 2:
        return f"root({kids[0]}, {kids[1]})"
    if tag == "mtr":
        return ", ".join(kids)
    if tag == "mtable":
        return "[" + "; ".join(kids) + "]"
    return squash(" ".join([el.text or "", *kids]))


def markdown_table(rows: Iterable[list[str]]) -> str:
    grid = [[squash(c).replace("|", "\\|") for c in r] for r in rows if any(c.strip() for c in r)]
    if not grid:
        return ""
    width = max(map(len, grid))
    grid = [r + [""] * (width - len(r)) for r in grid]
    lines = ["| " + " | ".join(r) + " |" for r in grid]
    return "\n".join([lines[0], "|" + "---|" * width, *lines[1:]])


def expand_spans(cells: list[list[tuple[str, int, int]]]) -> list[list[str]]:
    """Expand (text, colspan, rowspan) cells so every value sits under its own column."""
    out: list[list[str]] = []
    pending: dict[int, tuple[str, int]] = {}
    for row in cells:
        line: list[str] = []

        def fill() -> None:
            while len(line) in pending:
                text, left = pending[len(line)]
                if left > 1:
                    pending[len(line)] = (text, left - 1)
                else:
                    del pending[len(line)]
                line.append(text)
        for text, cs, rs in row:
            fill()
            for _ in range(max(1, min(cs, 50))):
                if rs > 1:
                    pending[len(line)] = (text, min(rs, 200) - 1)
                line.append(text)
        fill()
        out.append(line)
    return out


def to_int(value: str | None, default: int = 1) -> int:
    try:
        return int(value or default)
    except ValueError:
        return default
