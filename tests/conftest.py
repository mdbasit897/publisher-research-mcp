import httpx
import pytest

from publisher_research import logs
from publisher_research.config import Settings
from publisher_research.service import Service

FAKE = {"elsevier_api_key": "FAKE-elsevier-key-123", "elsevier_inst_token": "FAKE-inst-token-456",
        "springer_meta_key": "FAKE-springer-meta-789", "springer_oa_key": "FAKE-springer-oa-012",
        "ieee_api_key": "FAKE-ieee-key-345", "alphaxiv_api_key": "FAKE-alphaxiv-key-678",
        "contact_email": "tester@example.org"}


@pytest.fixture
def make_service(tmp_path, monkeypatch):
    """Service whose HTTP goes to ``handler``; pacing and backoff are off so tests stay fast."""
    monkeypatch.setattr("publisher_research.ratelimit.RateLimiter.acquire", _no_wait)
    monkeypatch.setattr("publisher_research.ratelimit.RateLimiter.penalize", lambda self, s: None)
    for v in FAKE.values():
        logs.register_secret(v)

    def make(handler, keys=True, **kw):
        settings = Settings(data_dir=tmp_path / "data", lock_dir=tmp_path, **(FAKE if keys is True else keys or {}), **kw)
        settings.data_dir.mkdir(exist_ok=True)
        return Service(settings, transport=httpx.MockTransport(handler), backoff=0.001)
    return make


async def _no_wait(self):
    return 0.0
