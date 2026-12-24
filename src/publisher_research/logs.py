"""JSON logging to stderr and a file, with credential redaction.

stdout belongs to the MCP stdio transport, so nothing here may write to it.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, quote_plus

REDACTED = "[REDACTED]"
_SECRETS: set[str] = set()
_PATTERNS = [
    re.compile(r"(?i)\b((?:api[_-]?key|apikey|insttoken|access[_-]?token|token|password|secret)=)[^&\s\"']+"),
    re.compile(r"(?i)((?:x-els-apikey|x-els-insttoken|x-els-authtoken|x-api-key)[\"']?\s*[:=]\s*[\"']?)[^\"'\s,}]+"),
    re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?(?:bearer|basic)?\s*)[^\"'\s,}]+"),
    re.compile(r"(?i)(bearer\s+)[a-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)(X-Amz-(?:Signature|Credential|Security-Token)=)[^&\s\"']+"),
]


def register_secret(value: str | None) -> None:
    if value and len(value) >= 4:
        _SECRETS.update({value, quote(value, safe=""), quote_plus(value)})


def redact(text: str) -> str:
    for s in sorted(_SECRETS, key=len, reverse=True):
        text = text.replace(s, REDACTED)
    for pat in _PATTERNS:
        text = pat.sub(lambda m: m.group(1) + REDACTED, text)
    return text


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
                   "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        payload.update(getattr(record, "data", None) or {})
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return redact(json.dumps(payload, ensure_ascii=False, default=str))


def setup_logging(level: str, path: Path | None) -> None:
    root = logging.getLogger("publisher_research")
    if root.handlers:
        return
    root.setLevel(level)
    root.propagate = False
    err = logging.StreamHandler(sys.stderr)
    err.setLevel(max(logging.WARNING, root.level))
    err.setFormatter(_Formatter())
    root.addHandler(err)
    if path is not None:
        fh = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(_Formatter())
        root.addHandler(fh)
    # httpx logs complete URLs, which can carry api_key parameters.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("pypdf").setLevel(logging.ERROR)  # font-encoding chatter


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"publisher_research.{name}")
