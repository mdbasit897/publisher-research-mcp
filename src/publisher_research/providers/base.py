"""Provider adapter interface. A new publisher is one subclass plus an entry in ``providers/__init__.py``."""

from __future__ import annotations

from typing import ClassVar

from ..config import CREDENTIALS, Settings
from ..errors import MissingCredentials, Unsupported
from ..http import HttpClient, HttpPool
from ..identifiers import Identifier
from ..models import Access, Capabilities, Document, Paper, SearchPage, SearchQuery
from ..ratelimit import Window


class Provider:
    name: ClassVar[str]
    label: ClassVar[str]
    caps: ClassVar[Capabilities]
    windows: ClassVar[list[Window]] = [(1, 0.5)]
    concurrency: ClassVar[int | None] = None  # 1 = one request in flight across all processes
    auth_hosts: ClassVar[tuple[str, ...]] = ()
    accepts: ClassVar[tuple[str, ...]] = ()  # identifier kinds lookup() understands
    doi_prefixes: ClassVar[tuple[str, ...]] = ()
    crossref_member: ClassVar[str | None] = None
    in_default_search: ClassVar[bool] = True
    skip_after_refusal: ClassVar[bool] = False  # leave out of default searches for a while after HTTP 401/403
    fulltext_first: ClassVar[bool] = True  # try the publisher before PMC?

    def __init__(self, settings: Settings, pool: HttpPool, shared: "object | None" = None):
        self.settings = settings
        self.shared = shared
        self.refused_until = 0.0
        headers, params = self.credentials()
        self.http = HttpClient(pool, self.name, self.windows, settings.lock_dir, auth_headers=headers, auth_params=params,
                               auth_hosts=self.auth_hosts, concurrency=self.concurrency or settings.max_concurrency,
                               ttl=settings.cache_days * 86400, proxy=self.proxy)

    def credentials(self) -> tuple[dict[str, str], dict[str, str]]:
        """(headers, query parameters) sent only to ``auth_hosts``."""
        return {}, {}

    @property
    def proxy(self) -> str | None:
        return None

    @property
    def configured(self) -> bool:
        return True

    def require(self) -> None:
        if not self.configured:
            names = " / ".join(CREDENTIALS.get(self.name, ()))
            raise MissingCredentials(f"{self.label} is not configured", provider=self.name,
                                     action=f"Set {names} in the server's .env file and restart the server.")

    def _unsupported(self, what: str) -> Unsupported:
        return Unsupported(f"{self.label} does not provide {what} through its API", provider=self.name)

    async def search(self, q: SearchQuery) -> SearchPage:
        raise self._unsupported("search")

    async def lookup(self, ident: Identifier) -> Paper:
        raise self._unsupported("metadata lookup")

    async def full_text(self, paper: Paper) -> Document:
        raise self._unsupported("full text")

    async def check_access(self, paper: Paper) -> Access | None:
        return None

    async def citations(self, paper: Paper, limit: int, page: int) -> SearchPage:
        raise self._unsupported("citing articles")

    async def probe(self) -> dict:
        """Smallest live request that shows whether the provider works for this caller."""
        page = await self.search(SearchQuery(query="machine learning", limit=1))
        return {"ok": bool(page.papers), "detail": f"search returned {page.total} matches"}


def quoted(text: str) -> str:
    return '"' + text.replace('"', " ").strip() + '"'


def as_int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def year_of(date: str | None) -> int | None:
    import re
    m = re.search(r"\b(1[5-9]|20|21)\d{2}\b", date or "")
    return int(m.group(0)) if m else None
