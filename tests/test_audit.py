import sqlite3

import pytest

from triage import audit
from triage.db import connect


def test_chain_verifies(tmp_path):
    db = connect(tmp_path / "a.db")
    for i in range(5):
        audit.record(db, "EVENT", actor="t", sop_uid=f"1.2.{i}", n=i)
    v = audit.verify(db)
    assert v == {"ok": True, "records": 5, "head": v["head"]}
    assert [r["details"]["n"] for r in audit.history(db, "1.2.3")] == [3]


def test_updates_and_deletes_are_blocked(tmp_path):
    db = connect(tmp_path / "a.db")
    audit.record(db, "EVENT", actor="t")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE audit_log SET actor = 'mallory'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM audit_log")


def test_tampering_is_detected(tmp_path):
    db = connect(tmp_path / "a.db")
    for i in range(4):
        audit.record(db, "SCORED", actor="t", score=i / 10)
    # An attacker with file access can drop the trigger, but not fix the hash chain.
    db.execute("DROP TRIGGER audit_no_update")
    db.execute("UPDATE audit_log SET details = '{\"score\": 0.99}' WHERE id = 2")
    assert audit.verify(db) == {"ok": False, "records": 1, "first_bad_id": 2}


def test_old_database_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    from triage.db import MIGRATIONS, SCHEMA
    # The release-1 schema: today's, minus every column added by a migration.
    v1 = "\n".join(l for l in SCHEMA.splitlines()
                   if not any(l.strip().startswith(c + " ") for c in MIGRATIONS["jobs"]))
    old = sqlite3.connect(path)
    old.executescript(v1)
    assert "last_attempt_at" not in {r[1] for r in old.execute("PRAGMA table_info(jobs)")}
    old.close()
    cols = {r["name"] for r in connect(path).execute("PRAGMA table_info(jobs)")}
    assert set(MIGRATIONS["jobs"]) <= cols
