"""SQLite cache for HTTP responses and parsed documents. Keys never contain credentials."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY, provider TEXT NOT NULL, kind TEXT NOT NULL, meta TEXT NOT NULL,
    body BLOB NOT NULL, fetched_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS cache_provider ON cache(provider, kind);
"""


def make_key(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class Cache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, timeout=30, check_same_thread=False)
        os.chmod(path, 0o600)  # may hold licensed full text
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    def get(self, key: str, *, stale: bool = False) -> tuple[dict, bytes, float] | None:
        with self._lock:
            row = self._db.execute("SELECT meta, body, fetched_at, expires_at FROM cache WHERE key=?",
                                   (key,)).fetchone()
        if row is None or (not stale and row[3] < time.time()):
            return None
        return json.loads(row[0]), row[1], row[2]

    def put(self, key: str, provider: str, kind: str, meta: dict, body: bytes, ttl: float) -> None:
        now = time.time()
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?,?,?)",
                             (key, provider, kind, json.dumps(meta), body, now, now + ttl))

    def purge(self, provider: str | None = None, expired_only: bool = False) -> int:
        sql, args = "DELETE FROM cache WHERE 1=1", []
        if provider:
            sql, args = sql + " AND provider=?", [provider]
        if expired_only:
            sql, args = sql + " AND expires_at<?", [*args, time.time()]
        with self._lock, self._db:
            return self._db.execute(sql, args).rowcount

    def stats(self) -> dict[str, dict[str, int]]:
        with self._lock:
            rows = self._db.execute("SELECT provider, COUNT(*), SUM(LENGTH(body)) FROM cache GROUP BY provider")
            return {p: {"entries": n, "bytes": b or 0} for p, n, b in rows}

    def close(self) -> None:
        self._db.close()
