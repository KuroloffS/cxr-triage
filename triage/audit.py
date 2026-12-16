"""Tamper-evident audit trail.

Each record stores the SHA-256 of the previous record, so changing or removing
any row breaks the chain from that point on; `verify()` finds the first break.
SQLite triggers (db.py) also block UPDATE/DELETE outright. Records hold UIDs and
hashes, never patient names.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .db import now, tx

GENESIS = "0" * 64


def _digest(prev_hash: str, ts: str, event: str, actor: str, sop_uid: str | None,
            study_uid: str | None, details: str) -> str:
    payload = json.dumps([prev_hash, ts, event, actor, sop_uid, study_uid, details], separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def record(conn: sqlite3.Connection, event: str, *, actor: str, sop_uid: str | None = None,
           study_uid: str | None = None, **details: Any) -> str:
    """Append one event. Safe to call from several processes at once."""
    body = json.dumps(details, sort_keys=True, default=str)
    with tx(conn):
        last = conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        prev = last["hash"] if last else GENESIS
        ts = now()
        h = _digest(prev, ts, event, actor, sop_uid, study_uid, body)
        conn.execute(
            "INSERT INTO audit_log (ts, event, actor, sop_uid, study_uid, details, prev_hash, hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, event, actor, sop_uid, study_uid, body, prev, h),
        )
    return h


def verify(conn: sqlite3.Connection) -> dict[str, Any]:
    prev = GENESIS
    n = 0
    for row in conn.execute("SELECT * FROM audit_log ORDER BY id"):
        expected = _digest(prev, row["ts"], row["event"], row["actor"], row["sop_uid"],
                           row["study_uid"], row["details"])
        if row["prev_hash"] != prev or row["hash"] != expected:
            return {"ok": False, "records": n, "first_bad_id": row["id"]}
        prev = row["hash"]
        n += 1
    return {"ok": True, "records": n, "head": prev}


def history(conn: sqlite3.Connection, sop_uid: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    if sop_uid:
        rows = conn.execute("SELECT * FROM audit_log WHERE sop_uid = ? ORDER BY id", (sop_uid,))
    else:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
    return [{**dict(r), "details": json.loads(r["details"])} for r in rows]
