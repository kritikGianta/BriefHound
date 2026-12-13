"""SQLite-backed response cache. Free job APIs have tiny quotas, so identical requests are served
from disk until they expire."""

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


def cache_key(namespace: str, params: dict[str, Any]) -> str:
    payload = json.dumps({"ns": namespace, **params}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


class ResponseCache:
    def __init__(self, path: Path | str, ttl_seconds: float):
        self.ttl = ttl_seconds
        self._lock = threading.Lock()
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        with self._lock:
            if str(path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS responses ("
                " key TEXT PRIMARY KEY, namespace TEXT NOT NULL,"
                " payload TEXT NOT NULL, created_at REAL NOT NULL)"
            )
            self._conn.commit()

    def get(self, namespace: str, params: dict[str, Any]) -> Any | None:
        if self.ttl <= 0:
            return None
        key = cache_key(namespace, params)
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, created_at FROM responses WHERE key = ?", (key,)
            ).fetchone()
        if not row or time.time() - row[1] > self.ttl:
            return None
        return json.loads(row[0])

    def set(self, namespace: str, params: dict[str, Any], payload: Any) -> None:
        if self.ttl <= 0:
            return
        key = cache_key(namespace, params)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO responses (key, namespace, payload, created_at)"
                " VALUES (?, ?, ?, ?)",
                (key, namespace, json.dumps(payload), time.time()),
            )
            self._conn.commit()

    def purge_expired(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM responses WHERE created_at < ?", (time.time() - self.ttl,)
            )
            self._conn.commit()
        return cur.rowcount
