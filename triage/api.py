"""Read side: worklist, per-study results, heat maps and the audit trail.

Every read of a patient's result is itself audited (event VIEWED), with the
caller taken from the X-User header. In production that header comes from the
hospital's SSO proxy, not from the client.
"""
from __future__ import annotations

import html
import time

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, Response

from . import audit, web
from .config import settings
from .db import connect, row_to_dict
from .orthanc_client import Orthanc
from .thresholds import load_thresholds

app = FastAPI(
    title="CXR triage",
    version="0.1.0",
    description="Chest X-ray triage behind a DICOM server: worklist, per-study results, heat maps "
                "and a hash-chained audit log. Research demo, not a medical device.",
)
db = connect(settings.db_path)
orthanc = Orthanc(settings)
links = web.Links(viewer_base=settings.viewer_base, repo_url=settings.repo_url)

PRIORITY_ORDER = "CASE priority WHEN 'URGENT' THEN 0 WHEN 'FLAGGED' THEN 1 WHEN 'ROUTINE' THEN 2 ELSE 3 END"


def _job(sop_uid: str) -> dict:
    row = db.execute("SELECT * FROM jobs WHERE sop_uid = ? ORDER BY id DESC LIMIT 1", (sop_uid,)).fetchone()
    if row is None:
        raise HTTPException(404, "unknown SOPInstanceUID")
    return row_to_dict(row)


@app.get("/health")
def health() -> dict:
    """Liveness of every part of the pipeline, for uptime monitors and the deploy check."""
    try:
        orthanc.system()
        pacs = "up"
    except Exception:
        pacs = "down"
    age = worker_heartbeat_age()
    worker = "up" if age is not None and age < settings.heartbeat_stale_seconds else "down"
    return {
        "status": "ok" if pacs == worker == "up" else "degraded",
        "orthanc": pacs,
        "worker": worker,
        "worker_heartbeat_age_s": None if age is None else round(age, 1),
        "audit_records": db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0],
    }


def worker_heartbeat_age() -> float | None:
    try:
        return time.time() - settings.heartbeat_file.stat().st_mtime
    except FileNotFoundError:
        return None


@app.get("/worklist")
def worklist(status: str = Query("done"), limit: int = Query(100, le=1000)) -> list[dict]:
    rows = db.execute(
        f"SELECT * FROM jobs WHERE status = ? ORDER BY {PRIORITY_ORDER}, top_score DESC, received_at LIMIT ?",
        (status, limit),
    )
    return [row_to_dict(r) for r in rows]


@app.get("/stats")
def stats() -> dict:
    by_status = dict(db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
    by_priority = dict(db.execute("SELECT priority, COUNT(*) FROM jobs WHERE status='done' GROUP BY priority").fetchall())
    lat = db.execute("SELECT AVG(latency_ms), MAX(latency_ms) FROM jobs WHERE status='done'").fetchone()
    return {"by_status": by_status, "by_priority": by_priority,
            "latency_ms": {"mean": lat[0], "max": lat[1]}}


@app.get("/studies/{sop_uid}")
def study(sop_uid: str, x_user: str = Header("anonymous")) -> dict:
    job = _job(sop_uid)
    audit.record(db, "VIEWED", actor=x_user, sop_uid=sop_uid, study_uid=job["study_uid"], what="result")
    return job


@app.get("/studies/{sop_uid}/heatmap.png")
def heatmap(sop_uid: str, x_user: str = Header("anonymous")) -> Response:
    job = _job(sop_uid)
    if not job.get("heatmap_instance"):
        raise HTTPException(404, "no heat map for this image")
    audit.record(db, "VIEWED", actor=x_user, sop_uid=sop_uid, study_uid=job["study_uid"], what="heatmap")
    return Response(orthanc.instance_preview(job["heatmap_instance"]), media_type="image/png")


@app.get("/audit")
def audit_log(sop_uid: str | None = None, limit: int = Query(200, le=5000)) -> list[dict]:
    return audit.history(db, sop_uid, limit)


@app.get("/audit/verify")
def audit_verify() -> dict:
    return audit.verify(db)


@app.get("/studies/{sop_uid}/image.png")
def image(sop_uid: str, x_user: str = Header("anonymous")) -> Response:
    """The original radiograph, rendered by Orthanc."""
    job = _job(sop_uid)
    audit.record(db, "VIEWED", actor=x_user, sop_uid=sop_uid, study_uid=job["study_uid"], what="image")
    return Response(orthanc.instance_preview(job["orthanc_instance"]), media_type="image/png")


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def page() -> str:
    jobs = worklist("done", 500)
    rejected = [row_to_dict(r) for r in db.execute(
        "SELECT * FROM jobs WHERE status = 'rejected' ORDER BY received_at DESC LIMIT 50")]
    failed = db.execute("SELECT COUNT(*) FROM jobs WHERE status = 'failed'").fetchone()[0]
    model = jobs[0]["model_version"] if jobs else None
    calibration = load_thresholds(settings, model)[1] if model else ""
    return web.landing(jobs, rejected, failed, audit.verify(db), model, calibration, links,
                       read_only=settings.access == "public")


@app.get("/view/{sop_uid}", response_class=HTMLResponse, include_in_schema=False)
def view(sop_uid: str, x_user: str = Header("anonymous")) -> str:
    job = _job(sop_uid)
    if job["status"] != "done":
        raise HTTPException(404, f"no result: study is {job['status']}")
    audit.record(db, "VIEWED", actor=x_user, sop_uid=sop_uid, study_uid=job["study_uid"], what="study page")
    thresholds, _ = load_thresholds(settings, job["model_version"])
    try:
        comments = str(orthanc.instance_tags(job["orthanc_instance"]).get("ImageComments", ""))
    except Exception:
        comments = ""
    reference = comments.removeprefix("NIH labels:").strip() or None
    return web.study_page(job, thresholds, reference, audit.history(db, sop_uid), links)
