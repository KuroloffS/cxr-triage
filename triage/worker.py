"""Triage worker: follow Orthanc's change feed, score new chest X-rays, write results back.

Flow for each new image (every step lands in the audit log):

    RECEIVED -> REJECTED (fails input gate)
             -> SCORED -> RESULT_STORED
             -> FAILED (retried up to MAX_ATTEMPTS)

The change-feed cursor is persisted, so a restart resumes where it stopped, and
jobs are unique per (SOPInstanceUID, model version), so replays are harmless.
"""
from __future__ import annotations

import hashlib
import json
import logging
import signal
import time
from io import BytesIO

import pydicom

from . import audit
from .config import Settings, settings
from .db import connect, get_cursor, now, set_cursor, tx
from .dicom_out import heatmap_sc, overlay, scores_sr
from .model import TriageModel
from .orthanc_client import Orthanc
from .thresholds import load_thresholds  # noqa: F401  (re-exported for tests)
from .validate import check, is_own_output

log = logging.getLogger("triage.worker")
ACTOR = "triage-worker"


def triage(scores: dict[str, float], s: Settings,
           thresholds: dict[str, float] | None = None) -> tuple[str, list[str]]:
    thresholds = thresholds or {}
    flagged = sorted((f for f, v in scores.items() if v >= thresholds.get(f, s.flag_threshold)),
                     key=lambda f: -scores[f])
    if any(f in s.urgent_findings for f in flagged):
        return "URGENT", flagged
    return ("FLAGGED" if flagged else "ROUTINE"), flagged


class Worker:
    def __init__(self, s: Settings = settings, model: TriageModel | None = None, orthanc: Orthanc | None = None):
        self.s = s
        self.db = connect(s.db_path)
        self.orthanc = orthanc or Orthanc(s)
        self.model = model or TriageModel(s.model_weights, s.device)
        self.running = True
        self.thresholds, source = load_thresholds(s, self.model.version)
        audit.record(self.db, "WORKER_STARTED", actor=ACTOR, model_version=self.model.version,
                     urgent_findings=s.urgent_findings, thresholds_source=source,
                     thresholds=self.thresholds or s.flag_threshold)

    # ---- change feed -------------------------------------------------------
    def poll_once(self) -> int:
        since = get_cursor(self.db, "orthanc_changes")
        feed = self.orthanc.changes(since)
        handled = 0
        for ch in feed["Changes"]:
            if ch["ChangeType"] == "StableSeries":
                for inst in self.orthanc.series_instances(ch["ID"]):
                    self.process(inst)
                    handled += 1
        with tx(self.db):
            set_cursor(self.db, "orthanc_changes", feed["Last"])
        handled += self.retry_failed()
        return handled

    def retry_failed(self) -> int:
        rows = self.db.execute(
            "SELECT orthanc_instance FROM jobs WHERE status = 'failed' AND attempts < ? AND model_version = ?"
            " AND last_attempt_at <= ?",
            (self.s.max_attempts, self.model.version, time.time() - self.s.retry_after_seconds),
        ).fetchall()
        for r in rows:
            self.process(r["orthanc_instance"])
        return len(rows)

    def run(self) -> None:
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "running", False))
        log.info("worker up, model %s, polling %s", self.model.version, self.s.orthanc_url)
        while self.running:
            self.s.heartbeat_file.touch()
            try:
                if self.poll_once() == 0:
                    time.sleep(self.s.poll_seconds)
            except Exception:                       # Orthanc down, network blip: keep going
                log.exception("poll failed")
                time.sleep(self.s.poll_seconds * 5)

    # ---- one image ---------------------------------------------------------
    def process(self, instance_id: str) -> str:
        raw = self.orthanc.instance_file(instance_id)
        ds = pydicom.dcmread(BytesIO(raw))
        if is_own_output(ds, self.s):
            return "own-output"

        sop, study = str(ds.SOPInstanceUID), str(ds.StudyInstanceUID)
        mv = self.model.version
        job = self.db.execute("SELECT * FROM jobs WHERE sop_uid = ? AND model_version = ?", (sop, mv)).fetchone()
        if job and (job["status"] in ("done", "rejected") or job["attempts"] >= self.s.max_attempts):
            return "duplicate"

        sha = hashlib.sha256(raw).hexdigest()
        if not job:
            with tx(self.db):
                self.db.execute(
                    "INSERT INTO jobs (orthanc_instance, sop_uid, study_uid, accession, patient_id, model_version,"
                    " status, input_sha256, received_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                    (instance_id, sop, study, str(ds.get("AccessionNumber", "")), str(ds.get("PatientID", "")),
                     mv, sha, now()),
                )
            audit.record(self.db, "RECEIVED", actor=ACTOR, sop_uid=sop, study_uid=study,
                         orthanc_instance=instance_id, input_sha256=sha, modality=str(ds.get("Modality", "")),
                         view=str(ds.get("ViewPosition", "")))

        reason = check(ds, self.s)
        if reason:
            with tx(self.db):
                self.db.execute("UPDATE jobs SET status='rejected', reject_reason=?, finished_at=? "
                                "WHERE sop_uid=? AND model_version=?", (reason, now(), sop, mv))
            audit.record(self.db, "REJECTED", actor=ACTOR, sop_uid=sop, study_uid=study, reason=reason)
            log.info("rejected %s: %s", sop, reason)
            return "rejected"

        t0 = time.perf_counter()
        try:
            pred = self.model.predict(ds)
            priority, flagged = triage(pred.scores, self.s, self.thresholds)
            top = max(pred.scores, key=pred.scores.get)
            audit.record(self.db, "SCORED", actor=ACTOR, sop_uid=sop, study_uid=study, model_version=mv,
                         priority=priority, flagged=flagged,
                         scores={k: round(v, 4) for k, v in pred.scores.items()})

            hm_score = pred.scores[pred.heatmap_finding]
            lines = [f"Priority: {priority}", f"Heat map: {pred.heatmap_finding} ({hm_score:.2f})"]
            lines += [f"{f}: {pred.scores[f]:.2f}" for f in flagged[:5]]
            picture = overlay(pred.display, pred.heatmap, lines, label=f"{pred.heatmap_finding} {hm_score:.2f}")
            sc_id = self.orthanc.upload(heatmap_sc(ds, picture, self.s, mv))
            sr_id = self.orthanc.upload(scores_sr(ds, pred.scores, priority, flagged, self.s, mv))
            latency = (time.perf_counter() - t0) * 1000

            with tx(self.db):
                self.db.execute(
                    "UPDATE jobs SET status='done', priority=?, top_finding=?, top_score=?, flagged=?, findings_json=?,"
                    " heatmap_instance=?, sr_instance=?, finished_at=?, latency_ms=?, error=NULL,"
                    " attempts=attempts+1 WHERE sop_uid=? AND model_version=?",
                    (priority, top, pred.scores[top], ",".join(flagged), json.dumps(pred.scores), sc_id, sr_id, now(), latency, sop, mv),
                )
            audit.record(self.db, "RESULT_STORED", actor=ACTOR, sop_uid=sop, study_uid=study,
                         heatmap_instance=sc_id, sr_instance=sr_id, latency_ms=round(latency, 1))
            log.info("%s %s top=%s %.2f (%.0f ms)", priority, sop, top, pred.scores[top], latency)
            return "done"
        except Exception as e:
            with tx(self.db):
                self.db.execute("UPDATE jobs SET status='failed', error=?, attempts=attempts+1, last_attempt_at=? "
                                "WHERE sop_uid=? AND model_version=?", (repr(e)[:500], time.time(), sop, mv))
            audit.record(self.db, "FAILED", actor=ACTOR, sop_uid=sop, study_uid=study, error=repr(e)[:500])
            log.exception("failed %s", sop)
            return "failed"


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for attempt in range(60):                      # wait for Orthanc on cold start
        try:
            Orthanc(settings).system()
            break
        except Exception:
            log.info("waiting for Orthanc (%d)", attempt)
            time.sleep(2)
    Worker().run()


if __name__ == "__main__":
    main()
