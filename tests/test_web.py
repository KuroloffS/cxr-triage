from triage import web

JOB = {
    "sop_uid": "1.2.3", "study_uid": "1.2.4", "accession": "<script>alert(1)</script>", "patient_id": "P&1",
    "priority": "URGENT", "flagged": "Pneumothorax", "findings": {"Pneumothorax": 0.81, "Nodule": 0.12},
    "top_finding": "Pneumothorax", "top_score": 0.81, "latency_ms": 420.0, "model_version": "m@1",
    "received_at": "2026-12-15T10:00:00.000+00:00", "reject_reason": None,
}
LIVE = web.Links(viewer_base="/pacs", repo_url="https://x/y")
STATIC = web.Links(repo_url="https://x/y", static=True)


def test_landing_escapes_dicom_values():
    rej = {**JOB, "sop_uid": "9", "accession": "LAT1", "reject_reason": "view LL <lateral>"}
    out = web.landing([JOB], [rej], 0, {"ok": True, "records": 7}, "m@1", "calibrated", LIVE, read_only=True)
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "P&amp;1" in out and "view LL &lt;lateral&gt;" in out
    assert "read-only" in out and "/view/1.2.3" in out and "/pacs/ui/app/" in out


def test_study_page_marks_findings_over_threshold():
    out = web.study_page(JOB, {"Pneumothorax": 0.7, "Nodule": 0.2}, "Pneumothorax", [], LIVE)
    assert "<b>Pneumothorax</b>" in out and "<b>Nodule</b>" not in out
    assert "left:70.0%" in out                                  # threshold tick
    assert "/pacs/stone-webviewer/index.html?study=1.2.4" in out
    assert "https://x/y" in out and "Reference label" in out


def test_static_snapshot_links_files_not_api_routes():
    page = web.landing([JOB], [], 0, {"ok": True, "records": 7}, "m@1", "calibrated", STATIC,
                       read_only=True, snapshot="16 Dec 2026")
    study = web.study_page(JOB, {}, None, [], STATIC)
    for out in (page, study):
        assert "href='/" not in out and "src='/" not in out      # nothing that needs the API behind it
        assert "/docs" not in out and "/health" not in out and "stone-webviewer" not in out
    assert "static snapshot of a real run on 16 Dec 2026" in page and "href='study-1.2.3.html'" in page
    assert "src='img/1.2.3-heatmap.jpg'" in study and "href='json/audit-1.2.3.json'" in study
