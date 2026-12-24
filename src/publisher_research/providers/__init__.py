"""Provider registry. To add a publisher: write a ``Provider`` subclass and list it here."""

from __future__ import annotations

from dataclasses import dataclass

from ..config import Settings
from ..http import HttpPool
from .alphaxiv import AlphaXiv
from .base import Provider
from .elsevier import ScienceDirect, Scopus
from .ieee import IEEE
from .open_publishers import ACM, JMIR, MDPI, PLOS, Frontiers
from .shared import PMC, ArXiv, Crossref, EuropePMC, Unpaywall
from .springer import Springer

SEARCHABLE: tuple[type[Provider], ...] = (ScienceDirect, Scopus, Springer, IEEE, AlphaXiv, PLOS, Frontiers, MDPI, JMIR, ACM,
                                          EuropePMC, Crossref)


@dataclass
class Shared:
    crossref: Crossref
    europepmc: EuropePMC
    pmc: PMC
    unpaywall: Unpaywall
    arxiv: ArXiv


def build(settings: Settings, pool: HttpPool) -> tuple[dict[str, Provider], Shared]:
    shared = Shared(Crossref(settings, pool), EuropePMC(settings, pool), PMC(settings, pool), Unpaywall(settings, pool),
                    ArXiv(settings, pool))
    own = {"crossref": shared.crossref, "europepmc": shared.europepmc}
    return {c.name: own.get(c.name) or c(settings, pool, shared) for c in SEARCHABLE}, shared
