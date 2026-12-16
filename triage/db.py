"""SQLite store for jobs, findings and the audit log.

SQLite in WAL mode is enough for one worker + one API process sharing a volume.
For a multi-worker deployment, swap this module for Postgres; the SQL is plain.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id               INTEGER PRIMARY KEY,
    orthanc_instance TEXT NOT NULL,
    sop_uid          TEXT NOT NULL,
    study_uid        TEXT NOT NULL,
    accession        TEXT,
    patient_id       TEXT,
    model_version    TEXT NOT NULL,
    status           TEXT NOT NULL,          -- pending | done | rejected | failed
    priority         TEXT,                   -- URGENT | FLAGGED | ROUTINE
    top_finding      TEXT,
    top_score        REAL,
    flagged          TEXT,                   -- comma list of findings over threshold
    findings_json    TEXT,
    reject_reason    TEXT,
    error            TEXT,
    attempts         INTEGER NOT NULL DEFAULT 0,
    input_sha256     TEXT,
    heatmap_instance TEXT,
    sr_instance      TEXT,
    received_at      TEXT NOT NULL,
    finished_at      TEXT,
    last_attempt_at  REAL,
    latency_ms       REAL,
    UNIQUE (sop_uid, model_version)
);
CREATE INDEX IF NOT EXISTS jobs_worklist ON jobs (status, priority, received_at);

CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    event     TEXT NOT NULL,
    actor     TEXT NOT NULL,
    sop_uid   TEXT,
    study_uid TEXT,
    details   TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash      TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS audit_sop ON audit_log (sop_uid);

CREATE TABLE IF NOT EXISTS cursor (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);

-- The audit log is append-only: the database itself refuses edits and deletes.
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


# Columns added after the first release. CREATE TABLE IF NOT EXISTS never alters an
# existing table, so add any column an older database is missing.
MIGRATIONS = {"jobs": {"last_attempt_at": "REAL", "flagged": "TEXT"}}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Write transaction that takes the lock up front, so concurrent writers serialise."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def get_cursor(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute("SELECT value FROM cursor WHERE name = ?", (name,)).fetchone()
    return row["value"] if row else 0


def set_cursor(conn: sqlite3.Connection, name: str, value: int) -> None:
    conn.execute(
        "INSERT INTO cursor (name, value) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
        (name, value),
    )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    if d.get("findings_json"):
        d["findings"] = json.loads(d.pop("findings_json"))
    else:
        d.pop("findings_json", None)
    return d
