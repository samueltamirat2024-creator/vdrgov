"""Agent state (SQLite). Survives restarts so a change is applied exactly once (WP5)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS processed (
  seq INTEGER PRIMARY KEY, block INTEGER NOT NULL, tx TEXT NOT NULL, kind TEXT NOT NULL,
  detail TEXT NOT NULL, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending (
  digest TEXT PRIMARY KEY, origin TEXT NOT NULL, seq INTEGER, op_index INTEGER NOT NULL,
  attempt INTEGER NOT NULL, submitter TEXT NOT NULL, body TEXT NOT NULL, op TEXT NOT NULL,
  status TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, result TEXT
);
CREATE INDEX IF NOT EXISTS pending_status ON pending(status);
"""


@dataclass
class Pending:
    digest: str
    origin: str  # "seq:<n>" or "sync:<did>"
    seq: int | None
    op_index: int
    attempt: int
    submitter: str
    body: dict[str, Any]
    op: dict[str, Any]
    status: str
    created: float
    updated: float


class Store:
    def __init__(self, path: str = ":memory:"):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        self._db.executescript(SCHEMA)

    # ------------------------------------------------------------------ meta
    def get(self, k: str, default: Any = None) -> Any:
        with self._lock:
            r = self._db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def put(self, k: str, v: Any) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, json.dumps(v)))

    # ------------------------------------------------------------------ processed seqs
    def last_seq(self) -> int:
        return int(self.get("last_seq", 0))

    def mark_processed(self, seq: int, block: int, tx: str, kind: str, detail: str) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            self._db.execute(
                "INSERT OR REPLACE INTO processed VALUES(?,?,?,?,?,?)", (seq, block, tx, kind, detail, time.time())
            )
            self._db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('last_seq',?)", (json.dumps(seq),))
            self._db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('last_seq_block',?)", (json.dumps(block),))
            self._db.execute("COMMIT")

    def block_of_origin(self, origin: str) -> int | None:
        """Governance block at which the change behind a pending request was read."""
        with self._lock:
            r = self._db.execute("SELECT v FROM meta WHERE k=?", (f"block:{origin}",)).fetchone()
        return json.loads(r[0]) if r else None

    def processed(self) -> list[tuple]:
        with self._lock:
            return self._db.execute("SELECT seq, kind, detail FROM processed ORDER BY seq").fetchall()

    # ------------------------------------------------------------------ pending requests
    def add_pending(self, p: Pending, at_block: int | None = None) -> bool:
        if at_block is not None:
            self.put(f"block:{p.origin}", at_block)
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO pending VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)",
                (p.digest, p.origin, p.seq, p.op_index, p.attempt, p.submitter, json.dumps(p.body),
                 json.dumps(p.op), p.status, p.created, p.updated),
            )
            return cur.rowcount == 1

    def has_origin(self, origin: str, op_index: int, attempt: int) -> bool:
        with self._lock:
            r = self._db.execute(
                "SELECT 1 FROM pending WHERE origin=? AND op_index=? AND attempt=?", (origin, op_index, attempt)
            ).fetchone()
        return r is not None

    def open_pending(self) -> list[Pending]:
        with self._lock:
            rows = self._db.execute(
                "SELECT digest,origin,seq,op_index,attempt,submitter,body,op,status,created,updated "
                "FROM pending WHERE status='pending' ORDER BY created"
            ).fetchall()
        return [Pending(r[0], r[1], r[2], r[3], r[4], r[5], json.loads(r[6]), json.loads(r[7]), r[8], r[9], r[10])
                for r in rows]

    def close(self, digest: str, status: str, result: Any = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE pending SET status=?, updated=?, result=? WHERE digest=?",
                (status, time.time(), json.dumps(result), digest),
            )

    def close_origin(self, origin: str, op_index: int, status: str) -> None:
        """When one attempt of an op lands, the other attempts of the same op are superseded."""
        with self._lock:
            self._db.execute(
                "UPDATE pending SET status=?, updated=? WHERE origin=? AND op_index=? AND status='pending'",
                (status, time.time(), origin, op_index),
            )

    def counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._db.execute("SELECT status, COUNT(*) FROM pending GROUP BY status").fetchall())
