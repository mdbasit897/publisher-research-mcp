"""Settings from environment variables and an optional git-ignored ``.env`` file.

Real environment variables win over ``.env``. Secret values are registered with the
log redactor and are never part of ``repr``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from .errors import ConfigError
from .logs import register_secret

APP = "publisher-research-mcp"

#: provider -> variables that enable it
CREDENTIALS = {
    "sciencedirect": ("ELSEVIER_API_KEY",),
    "scopus": ("ELSEVIER_API_KEY",),
    "springer": ("SPRINGER_META_API_KEY", "SPRINGER_OPENACCESS_API_KEY"),
    "ieee": ("IEEE_API_KEY",),
    "alphaxiv": ("ALPHAXIV_API_KEY",),
}


def _home() -> tuple[Path, Path]:
    """(directory holding .env, data directory)."""
    env = os.environ.get("PUBLISHER_RESEARCH_HOME")
    if env:
        root = Path(env).expanduser().resolve()
        return root, root / "data"
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").exists() and (parent / "src" / "publisher_research").exists():
            return parent, parent / "data"
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / APP
    return cfg, data


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    lock_dir: Path
    elsevier_api_key: str | None = field(default=None, repr=False)
    elsevier_inst_token: str | None = field(default=None, repr=False)
    springer_meta_key: str | None = field(default=None, repr=False)
    springer_oa_key: str | None = field(default=None, repr=False)
    ieee_api_key: str | None = field(default=None, repr=False)
    alphaxiv_api_key: str | None = field(default=None, repr=False)
    contact_email: str | None = field(default=None, repr=False)
    elsevier_proxy: str | None = field(default=None, repr=False)  # e.g. an SSH tunnel to the campus network
    timeout: float = 30.0
    provider_deadline: float = 45.0
    download_deadline: float = 150.0  # full text and PDFs, per source
    max_retries: int = 2
    max_concurrency: int = 4
    cache_days: float = 14.0
    fulltext_cache_days: float = 90.0
    max_download_mb: int = 60
    log_level: str = "INFO"

    def credential_status(self) -> dict[str, bool]:
        """Booleans only."""
        return {
            "ELSEVIER_API_KEY": bool(self.elsevier_api_key),
            "ELSEVIER_INST_TOKEN": bool(self.elsevier_inst_token),
            "SPRINGER_META_API_KEY": bool(self.springer_meta_key),
            "SPRINGER_OPENACCESS_API_KEY": bool(self.springer_oa_key),
            "IEEE_API_KEY": bool(self.ieee_api_key),
            "ALPHAXIV_API_KEY": bool(self.alphaxiv_api_key),
            "CONTACT_EMAIL": bool(self.contact_email),
            "ELSEVIER_PROXY": bool(self.elsevier_proxy),
        }


def load_settings(env_file: Path | None = None) -> Settings:
    root, data = _home()
    path = env_file or Path(os.environ.get("PUBLISHER_RESEARCH_ENV_FILE") or root / ".env").expanduser()
    values = {**(dotenv_values(path) if path.is_file() else {}), **os.environ}

    def get(name: str) -> str | None:
        v = (values.get(name) or "").strip()
        return None if not v or v.lower().startswith(("your-", "your_", "<")) else v

    def secret(name: str) -> str | None:
        v = get(name)
        register_secret(v)
        return v

    def num(name: str, default: float) -> float:
        try:
            return float(get(name) or default)
        except ValueError:
            return default

    data = Path(get("PUBLISHER_RESEARCH_DATA_DIR") or data).expanduser()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    lock = Path(get("PUBLISHER_RESEARCH_LOCK_DIR") or cache / APP / "ratelimit").expanduser()
    for d in (data, lock):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    proxy = get("ELSEVIER_PROXY")
    if proxy:
        parts = urlsplit(proxy)
        if parts.scheme not in ("socks5", "socks5h", "http", "https") or not parts.hostname:
            raise ConfigError("ELSEVIER_PROXY must look like socks5h://127.0.0.1:1080", action="Correct it in .env.")
        register_secret(parts.password)
    email = get("CONTACT_EMAIL")
    if email and "@" not in email:
        email = None
    register_secret(email)
    return Settings(
        data_dir=data, lock_dir=lock,
        elsevier_api_key=secret("ELSEVIER_API_KEY"), elsevier_inst_token=secret("ELSEVIER_INST_TOKEN"),
        springer_meta_key=secret("SPRINGER_META_API_KEY"), springer_oa_key=secret("SPRINGER_OPENACCESS_API_KEY"),
        ieee_api_key=secret("IEEE_API_KEY"), alphaxiv_api_key=secret("ALPHAXIV_API_KEY"), contact_email=email,
        elsevier_proxy=proxy,
        timeout=num("HTTP_TIMEOUT", 30), provider_deadline=num("PROVIDER_DEADLINE", 45),
        download_deadline=num("DOWNLOAD_DEADLINE", 150),
        max_retries=int(num("HTTP_MAX_RETRIES", 2)), max_concurrency=max(1, int(num("MAX_CONCURRENCY", 4))),
        cache_days=num("CACHE_DAYS", 14), fulltext_cache_days=num("FULLTEXT_CACHE_DAYS", 90),
        max_download_mb=int(num("MAX_DOWNLOAD_MB", 60)), log_level=(get("LOG_LEVEL") or "INFO").upper(),
    )
