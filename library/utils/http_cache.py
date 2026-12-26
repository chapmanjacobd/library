"""Small persistent HTTP cache for conditional page fetches (ETag/Last-Modified)."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

CACHE_ENV = "LIBRARY_HTTP_CACHE"
DEFAULT_MAX_BODY_BYTES = 5 * 1024 * 1024


def default_cache_path() -> Path:
    override = os.getenv(CACHE_ENV)
    if override:
        return Path(override).expanduser()
    cache_home = os.getenv("XDG_CACHE_HOME")
    base = Path(cache_home).expanduser() if cache_home else Path("~/.cache").expanduser()
    return base / "library" / "http_cache.db"


class HttpCache:
    def __init__(self, path: str | Path | None = None, *, max_body_bytes: int = DEFAULT_MAX_BODY_BYTES):
        self.path = Path(path).expanduser() if path else default_cache_path()
        self.max_body_bytes = max_body_bytes
        self._lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        if self._initialized:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS http_cache (
                    url TEXT PRIMARY KEY,
                    etag TEXT,
                    last_modified TEXT,
                    content_type TEXT,
                    body BLOB NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
        self._initialized = True

    def get(self, url: str) -> dict | None:
        with self._lock:
            self._ensure_schema()
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT url, etag, last_modified, content_type, body, updated_at FROM http_cache WHERE url = ?",
                    (url,),
                ).fetchone()
        return dict(row) if row else None

    def headers_for(self, url: str) -> dict[str, str]:
        entry = self.get(url)
        if not entry:
            return {}
        headers: dict[str, str] = {}
        if entry.get("etag"):
            headers["If-None-Match"] = str(entry["etag"])
        if entry.get("last_modified"):
            headers["If-Modified-Since"] = str(entry["last_modified"])
        return headers

    def put(
        self,
        url: str,
        *,
        body: bytes,
        etag: str | None = None,
        last_modified: str | None = None,
        content_type: str | None = None,
    ) -> bool:
        if len(body) > self.max_body_bytes:
            return False
        with self._lock:
            self._ensure_schema()
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO http_cache (url, etag, last_modified, content_type, body, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(url) DO UPDATE SET
                        etag = excluded.etag,
                        last_modified = excluded.last_modified,
                        content_type = excluded.content_type,
                        body = excluded.body,
                        updated_at = excluded.updated_at
                    """,
                    (url, etag, last_modified, content_type, body, int(time.time())),
                )
        return True

    def delete(self, url: str) -> None:
        with self._lock:
            self._ensure_schema()
            with self._connect() as conn:
                conn.execute("DELETE FROM http_cache WHERE url = ?", (url,))

    def clear(self) -> None:
        with self._lock:
            self._ensure_schema()
            with self._connect() as conn:
                conn.execute("DELETE FROM http_cache")
