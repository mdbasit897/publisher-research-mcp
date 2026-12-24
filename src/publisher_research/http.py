"""Async HTTP for provider adapters: pooling, pacing, retries, caching and credential scoping.

Credentials are attached only to requests whose host is in the client's ``auth_hosts``. Redirects
are followed by hand because httpx strips only ``Authorization`` on a host change, not headers
such as ``X-ELS-APIKey``.
"""

from __future__ import annotations

import asyncio
import email.utils
import ipaddress
import json
import random
import socket
import time
from contextvars import ContextVar
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from . import __version__
from .cache import Cache, make_key
from .errors import (AuthFailed, BadResponse, MissingCredentials, NotFound, PublisherError, RateLimited, Unavailable)
from .logs import get_logger, redact
from .ratelimit import RateLimiter, Window

log = get_logger("http")
#: A SOCKS handshake has no timeout of its own; a stalled tunnel connection would otherwise wait forever.
PROXY_RESPONSE_TIMEOUT = 15.0
#: True inside a live test: answers must come from the provider, never from the cache.
FRESH: ContextVar[bool] = ContextVar("fresh", default=False)
RETRYABLE = {408, 425, 429, 500, 502, 503, 504}
USER_AGENT = f"publisher-research-mcp/{__version__} (academic research client)"


@dataclass
class Resp:
    status: int
    content: bytes
    headers: dict[str, str]
    url: str  # redacted, safe to return and store
    fetched_at: float = field(default_factory=time.time)
    from_cache: bool = False
    stale: bool = False

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        try:
            return json.loads(self.content)
        except ValueError as exc:
            raise BadResponse(f"expected JSON from {self.url}, got {self.content_type or 'unknown type'}") from exc


def _retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        try:
            return max(0.0, email.utils.parsedate_to_datetime(raw).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


async def assert_public(url: str) -> None:
    """Refuse URLs from third-party metadata that point into the local or university network."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443):
        raise BadResponse("refusing to fetch a non-HTTPS or non-standard URL supplied by metadata")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise Unavailable(f"cannot resolve host {parts.hostname}") from exc
    if any(not ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos):
        raise BadResponse(f"refusing to fetch from non-public address ({parts.hostname})")


class HttpPool:
    """Owns the connection pool and cache shared by all provider clients."""

    def __init__(self, cache: Cache | None, *, timeout: float = 30.0, max_retries: int = 2, max_bytes: int = 60 << 20,
                 transport: httpx.AsyncBaseTransport | None = None, backoff: float = 1.0):
        self.cache = cache
        self.max_retries = max_retries
        self.max_bytes = max_bytes
        self.backoff = backoff
        self._options = dict(timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)), transport=transport,
                             follow_redirects=False, headers={"User-Agent": USER_AGENT},
                             limits=httpx.Limits(max_connections=40, max_keepalive_connections=20))
        self.client = httpx.AsyncClient(**self._options)
        self._proxied: dict[str, httpx.AsyncClient] = {}

    def client_for(self, proxy: str | None) -> httpx.AsyncClient:
        if not proxy:
            return self.client
        if proxy not in self._proxied:
            self._proxied[proxy] = httpx.AsyncClient(**self._options, proxy=proxy)
        return self._proxied[proxy]

    async def aclose(self) -> None:
        for c in (self.client, *self._proxied.values()):
            await c.aclose()


class HttpClient:
    def __init__(self, pool: HttpPool, provider: str, windows: list[Window], lock_dir, *, concurrency: int = 4,
                 auth_headers: dict[str, str] | None = None, auth_params: dict[str, str] | None = None,
                 auth_hosts: tuple[str, ...] = (), ttl: float = 14 * 86400, proxy: str | None = None):
        self.pool = pool
        self.proxied = bool(proxy)
        self.client = pool.client_for(proxy)
        self.provider = provider
        self.limiter = RateLimiter(provider, windows, lock_dir, exclusive=concurrency == 1)
        self.auth_headers = auth_headers or {}
        self.auth_params = auth_params or {}
        self.auth_hosts = auth_hosts
        self.ttl = ttl
        self._sem = asyncio.Semaphore(concurrency)
        self._failures = 0
        self._open_until = 0.0
        self.stats = {"requests": 0, "cache_hits": 0, "retries": 0, "errors": 0, "rate_limited": 0}
        self.last_error: str | None = None
        self.last_ok: float | None = None
        self.quota: dict[str, str] = {}
        #: optional provider hook: (status, body text) -> (message, action) for refusals with a known meaning
        self.explain: Callable[[int, str], tuple[str, str] | None] = lambda status, text: None

    async def request(self, method: str, url: str, *, params: dict[str, Any] | None = None, body: Any = None,
                      headers: dict[str, str] | None = None, ttl: float | None = None, auth: bool = True,
                      cache_if: Callable[[Resp], bool] | None = None, ok: tuple[int, ...] = (200,),
                      untrusted_url: bool = False, retries: int | None = None) -> Resp:
        params = {k: str(v) for k, v in (params or {}).items() if v is not None}
        headers = headers or {}
        ttl = self.ttl if ttl is None else ttl
        cache = self.pool.cache if ttl > 0 and not FRESH.get() else None
        key = make_key(self.provider, method, url, params, body, headers.get("Accept"))
        if cache and (hit := cache.get(key)):
            self.stats["cache_hits"] += 1
            return Resp(200, hit[1], hit[0]["headers"], hit[0]["url"], hit[2], from_cache=True)
        try:
            resp = await self._send(method, url, params, body, headers, auth, ok, untrusted_url,
                                    self.pool.max_retries if retries is None else retries)
        except PublisherError as exc:
            self.stats["errors"] += 1
            self.last_error = redact(exc.message)
            if cache and isinstance(exc, (Unavailable, RateLimited)) and (hit := cache.get(key, stale=True)):
                return Resp(200, hit[1], hit[0]["headers"], hit[0]["url"], hit[2], from_cache=True, stale=True)
            raise
        self.last_ok, self.last_error = time.time(), None
        if cache and resp.status == 200 and (cache_if is None or cache_if(resp)):
            keep = {k: v for k, v in resp.headers.items() if k in ("content-type", "x-els-status")}
            cache.put(key, self.provider, "http", {"headers": keep, "url": resp.url}, resp.content, ttl)
        return resp

    async def _send(self, method, url, params, body, headers, auth, ok, untrusted, retries) -> Resp:
        if time.time() < self._open_until:
            raise Unavailable(f"{self.provider} is paused after repeated failures",
                              provider=self.provider, retry_after=round(self._open_until - time.time()),
                              action="Use other providers, or retry after the pause.")
        attempt = 0
        while True:
            try:
                async with self._sem, self.limiter.slot():
                    self.stats["requests"] += 1
                    r, content = await self._follow(method, url, params, body, headers, auth, untrusted)
                error = None
            except httpx.TransportError as exc:
                if self.proxied and isinstance(exc, (httpx.ConnectError, httpx.ProxyError)):
                    # Not the provider's fault: no retries, no pause, so it works as soon as the tunnel is back.
                    raise Unavailable(f"cannot connect through the proxy configured for {self.provider}",
                                      provider=self.provider, action="Start the tunnel to your university network, or remove "
                                      "ELSEVIER_PROXY from .env when you are on campus.") from exc
                r, content, error = None, b"", f"network error ({type(exc).__name__})"
            if r is not None and r.status_code in ok:
                self._failures = 0
                return Resp(r.status_code, content, {k.lower(): v for k, v in r.headers.items()}, redact(str(r.url)))
            if r is not None and r.status_code not in RETRYABLE:
                self._failures = 0
                raise self._error(r, content)
            wait = _retry_after(r.headers) if r is not None else None
            if r is not None and r.status_code == 429:
                self.stats["rate_limited"] += 1
                quota = "quota" in (r.headers.get("x-els-status", "") + content[:500].decode("utf-8", "replace")).lower()
                if quota or attempt >= retries or (wait or 0) > 20:
                    self.limiter.penalize(wait or 5.0)
                    raise RateLimited(f"{self.provider} {'quota exhausted' if quota else 'rate limit reached'}",
                                      provider=self.provider, status=429, retry_after=wait,
                                      action="Wait before retrying, or use another provider.")
            if attempt >= retries:
                self._failures += 1
                if self._failures >= 3:
                    self._open_until = time.time() + 60
                raise Unavailable(f"{self.provider}: {error or f'HTTP {r.status_code}'} after {attempt + 1} attempts",
                                  provider=self.provider, status=r.status_code if r is not None else None,
                                  action="Temporary provider or network problem; retry later or use another provider.")
            delay = max(wait or 0.0, random.uniform(0.5, 1.0) * self.pool.backoff * 2 ** attempt)
            log.warning("retrying", extra={"data": {"provider": self.provider, "attempt": attempt + 1,
                                                    "status": r.status_code if r is not None else error,
                                                    "delay_s": round(delay, 2)}})
            if r is not None and r.status_code == 429:
                self.limiter.penalize(delay)  # slow every process down, not just this request
            self.stats["retries"] += 1
            attempt += 1
            await asyncio.sleep(delay)

    async def _follow(self, method, url, params, body, headers, auth, untrusted) -> tuple[httpx.Response, bytes]:
        for _ in range(6):
            if untrusted:
                await assert_public(url)
            host = urlsplit(url).hostname or ""
            send_headers, send_params = dict(headers), dict(params)
            if auth and host in self.auth_hosts and url.startswith("https://"):
                send_headers.update(self.auth_headers)
                send_params.update(self.auth_params)
            t0 = time.time()
            req = self.client.build_request(method, url, params=send_params or None, json=body,
                                                 headers=send_headers)
            sending = self.client.send(req, stream=True)
            if self.proxied:
                try:
                    r = await asyncio.wait_for(sending, PROXY_RESPONSE_TIMEOUT)
                except (TimeoutError, asyncio.TimeoutError) as exc:
                    raise httpx.ReadTimeout("no response through the proxy", request=req) from exc
            else:
                r = await sending
            try:
                content = bytearray()
                async for chunk in r.aiter_bytes():
                    content += chunk
                    if len(content) > self.pool.max_bytes:
                        raise BadResponse(f"response exceeds {self.pool.max_bytes >> 20} MB", provider=self.provider,
                                          action="Raise MAX_DOWNLOAD_MB if this file is expected.")
            finally:
                await r.aclose()
            log.info("http", extra={"data": {"provider": self.provider, "method": method, "url": str(r.url),
                                             "status": r.status_code, "bytes": len(content),
                                             "elapsed_s": round(time.time() - t0, 2)}})
            self.quota.update({k.lower(): v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit")})
            if r.is_redirect and "location" in r.headers:
                url, params = urljoin(str(r.url.copy_with(query=None)), r.headers["location"]), {}
                if r.status_code == 303:
                    method, body = "GET", None
                continue
            return r, bytes(content)
        raise BadResponse(f"{self.provider}: too many redirects", provider=self.provider)

    def _error(self, r: httpx.Response, content: bytes) -> PublisherError:
        status = r.status_code
        detail = redact(" ".join(content[:300].decode("utf-8", "replace").split()))
        if status in (404, 410):
            return NotFound(f"{self.provider} has no such record", provider=self.provider, status=status)
        if status in (401, 403):
            if known := self.explain(status, detail):
                return AuthFailed(known[0], provider=self.provider, status=status, action=known[1])
            if self.auth_headers or self.auth_params:
                return AuthFailed(f"{self.provider} refused the request (HTTP {status}): {detail}",
                                  provider=self.provider, status=status,
                                  action="Check the key, its entitlements, and that you are on the subscribed network.")
            return MissingCredentials(f"{self.provider} refused the request (HTTP {status})",
                                      provider=self.provider, status=status)
        return BadResponse(f"{self.provider}: HTTP {status}: {detail}", provider=self.provider, status=status)

    async def get_json(self, url: str, params: dict[str, Any] | None = None, **kw) -> Any:
        kw.setdefault("headers", {"Accept": "application/json"})
        return (await self.request("GET", url, params=params, **kw)).json()
