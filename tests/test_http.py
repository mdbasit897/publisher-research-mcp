import asyncio
import json
import time

import httpx
import pytest

from publisher_research import logs
from publisher_research.cache import Cache
from publisher_research.config import load_settings
from publisher_research.errors import AuthFailed, BadResponse, NotFound, RateLimited, Unavailable
from publisher_research.http import HttpClient, HttpPool, assert_public
from publisher_research.ratelimit import RateLimiter

SECRET = "FAKE-secret-value-abcdef"


@pytest.fixture
def client(tmp_path):
    logs.register_secret(SECRET)

    def make(handler, **kw):
        pool = HttpPool(Cache(tmp_path / "c.sqlite"), transport=httpx.MockTransport(handler), backoff=0.001, max_retries=2,
                        max_bytes=1000)
        kw.setdefault("auth_headers", {"X-ELS-APIKey": SECRET})
        return HttpClient(pool, "p", [], None, auth_hosts=("api.good.org",), **kw)
    return make


async def test_credentials_stay_on_their_host(client):
    seen = []

    def handler(req):
        seen.append((req.url.host, req.headers.get("x-els-apikey"), str(req.url)))
        if req.url.host == "api.good.org":
            return httpx.Response(302, headers={"location": "https://cdn.other.org/file"})
        return httpx.Response(200, content=b"ok")
    c = client(handler, auth_params={"api_key": SECRET})
    await c.request("GET", "https://api.good.org/x")
    assert seen[0][1] == SECRET and SECRET in seen[0][2]
    assert seen[1][0] == "cdn.other.org" and seen[1][1] is None and SECRET not in seen[1][2]


async def test_errors_and_cache_never_contain_the_key(client, tmp_path):
    c = client(lambda r: httpx.Response(401, text=f"bad key {SECRET} for {r.url}"), auth_params={"api_key": SECRET})
    with pytest.raises(AuthFailed) as e:
        await c.request("GET", "https://api.good.org/x")
    assert SECRET not in json.dumps(e.value.as_dict())
    c = client(lambda r: httpx.Response(200, content=b"{}"), auth_params={"api_key": SECRET})
    r = await c.request("GET", "https://api.good.org/x", params={"q": "a"})
    c.pool.cache.close()
    assert SECRET not in r.url and SECRET.encode() not in (tmp_path / "c.sqlite").read_bytes()


async def test_retry_then_success_and_caching(client):
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("down")
        return httpx.Response(503) if len(calls) == 2 else httpx.Response(200, content=b"1")
    c = client(handler)
    assert (await c.request("GET", "https://api.good.org/x")).content == b"1"
    assert (await c.request("GET", "https://api.good.org/x")).from_cache and len(calls) == 3


async def test_quota_exhaustion_is_not_retried(client):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(429, headers={"X-ELS-Status": "QUOTA_EXCEEDED"})
    with pytest.raises(RateLimited):
        await client(handler).request("GET", "https://api.good.org/x")
    assert len(calls) == 1


async def test_circuit_breaker_and_stale_cache(client):
    state = {"up": True}
    c = client(lambda r: httpx.Response(200, content=b"old") if state["up"] else httpx.Response(500))
    await c.request("GET", "https://api.good.org/x", ttl=0.01)
    state["up"] = False
    time.sleep(0.02)
    r = await c.request("GET", "https://api.good.org/x", ttl=0.01)
    assert r.stale and r.content == b"old"
    for _ in range(3):
        with pytest.raises(Unavailable):
            await c.request("GET", "https://api.good.org/y")
    n = c.stats["requests"]
    with pytest.raises(Unavailable, match="paused"):
        await c.request("GET", "https://api.good.org/y")
    assert c.stats["requests"] == n


async def test_cache_if_and_limits(client):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(404) if req.url.path == "/none" else httpx.Response(200, content=b"x" * (2000 if req.url.path == "/big" else 5))
    c = client(handler)
    for _ in range(2):
        await c.request("GET", "https://api.good.org/x", cache_if=lambda r: False)
    assert len(calls) == 2
    with pytest.raises(BadResponse, match="exceeds"):
        await c.request("GET", "https://api.good.org/big")
    with pytest.raises(NotFound):
        await c.request("GET", "https://api.good.org/none")


@pytest.mark.parametrize("url", ["http://example.org/a.pdf", "https://127.0.0.1/a", "https://10.0.0.5/a", "https://[::1]/a",
                                 "https://169.254.169.254/latest", "https://example.org:8443/a"])
async def test_metadata_urls_cannot_reach_internal_hosts(url):
    with pytest.raises((BadResponse, Unavailable)):
        await assert_public(url)


async def test_rate_limiter_spacing_across_instances(tmp_path):
    a, b = RateLimiter("x", [(1, 0.1)], tmp_path), RateLimiter("x", [(1, 0.1)], tmp_path)  # two processes share the file
    t0 = time.time()
    for lim in (a, b, a, b):
        await lim.acquire()
    assert time.time() - t0 >= 0.29
    w = RateLimiter("w", [(3, 60.0)], tmp_path)
    slots = [w._reserve() for _ in range(4)]
    assert slots[3] - slots[0] >= 59.9
    a.penalize(5)
    assert b._reserve() - time.time() > 4.5


async def test_stalled_tunnel_times_out_and_is_retried(client, monkeypatch):
    monkeypatch.setattr("publisher_research.http.PROXY_RESPONSE_TIMEOUT", 0.05)
    calls = []

    async def handler(req):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(30)
        return httpx.Response(200, content=b"ok")
    c = client(handler)
    c.proxied = True
    assert (await asyncio.wait_for(c.request("GET", "https://api.good.org/x"), 5)).content == b"ok" and len(calls) == 2


async def test_exclusive_provider_has_one_request_in_flight(tmp_path):
    active = peak = 0

    async def use(lim):
        nonlocal active, peak
        async with lim.slot():
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
    lims = [RateLimiter("e", [(1, 0.001)], tmp_path, exclusive=True) for _ in range(4)]
    await asyncio.gather(*(use(x) for x in lims))
    assert peak == 1
    waiting = asyncio.create_task(use(lims[0]))
    waiting.cancel()  # a timed-out request must not keep the lock
    await asyncio.gather(waiting, return_exceptions=True)
    await asyncio.wait_for(use(lims[1]), 1)


def test_settings_hide_values(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(f"ELSEVIER_API_KEY={SECRET}\nIEEE_API_KEY=your-key-here\n")
    monkeypatch.setenv("PUBLISHER_RESEARCH_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("PUBLISHER_RESEARCH_LOCK_DIR", str(tmp_path / "l"))
    for k in ("ELSEVIER_API_KEY", "IEEE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    s = load_settings(env)
    assert s.elsevier_api_key == SECRET and SECRET not in repr(s)
    assert s.credential_status()["ELSEVIER_API_KEY"] is True and s.credential_status()["IEEE_API_KEY"] is False
    assert SECRET not in logs.redact(f"https://x?apiKey={SECRET} Authorization: Bearer {SECRET}")
    assert "zzzz9999" not in logs.redact("GET /?insttoken=zzzz9999&api_key=zzzz9999 'X-ELS-APIKey': 'zzzz9999'")
