from io import BytesIO

import pydicom

from triage import audit
from triage.worker import Worker, triage

from .conftest import FakeModel, FakeOrthanc, make_cxr


def events(w, sop):
    return [e["event"] for e in audit.history(w.db, sop)]


def test_triage_rules(settings):
    assert triage({"Pneumothorax": 0.7, "Nodule": 0.2}, settings) == ("URGENT", ["Pneumothorax"])
    assert triage({"Nodule": 0.6, "Mass": 0.1}, settings) == ("FLAGGED", ["Nodule"])
    assert triage({"Nodule": 0.2}, settings) == ("ROUTINE", [])
    # Calibrated per-finding thresholds override the default.
    assert triage({"Pneumothorax": 0.7}, settings, {"Pneumothorax": 0.8}) == ("ROUTINE", [])
    assert triage({"Nodule": 0.3}, settings, {"Nodule": 0.25}) == ("FLAGGED", ["Nodule"])


def test_thresholds_ignored_for_other_model_version(settings, tmp_path):
    import dataclasses, json
    from triage.worker import load_thresholds
    f = tmp_path / "th.json"
    f.write_text(json.dumps({"model_version": "other@1", "thresholds": {"Nodule": 0.9}}))
    s = dataclasses.replace(settings, thresholds_file=f)
    assert load_thresholds(s, "other@1")[0] == {"Nodule": 0.9}
    assert load_thresholds(s, "fake@0")[0] == {}


def test_happy_path_writes_results_back_and_audits(settings):
    pacs, w = FakeOrthanc(), None
    ds = make_cxr()
    pacs.add(ds)
    w = Worker(settings, model=FakeModel(), orthanc=pacs)

    assert w.poll_once() == 1
    job = dict(w.db.execute("SELECT * FROM jobs").fetchone())
    assert job["status"] == "done" and job["priority"] == "URGENT" and job["top_finding"] == "Pneumothorax"
    assert job["flagged"] == "Pneumothorax"
    assert events(w, ds.SOPInstanceUID) == ["RECEIVED", "SCORED", "RESULT_STORED"]

    sc = pydicom.dcmread(BytesIO(pacs.files[job["heatmap_instance"]]))
    sr = pydicom.dcmread(BytesIO(pacs.files[job["sr_instance"]]))
    for out in (sc, sr):
        assert out.StudyInstanceUID == ds.StudyInstanceUID           # files under the same study
        assert out.PatientID == ds.PatientID
        assert out.SeriesInstanceUID != ds.SeriesInstanceUID
        assert out.SoftwareVersions == FakeModel.version
        assert out.ReferencedImageSequence[0].ReferencedSOPInstanceUID == ds.SOPInstanceUID
    assert sc.PhotometricInterpretation == "RGB" and sc.BurnedInAnnotation == "YES"
    assert sr.Modality == "SR" and any("Pneumothorax: 0.800" in i.TextValue for i in sr.ContentSequence)

    # Our two uploads appear in the change feed; the worker must ignore them.
    assert w.poll_once() == 2
    assert w.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    assert audit.verify(w.db)["ok"]


def test_replay_is_idempotent(settings):
    pacs = FakeOrthanc()
    iid = pacs.add(make_cxr())
    w = Worker(settings, model=FakeModel(), orthanc=pacs)
    assert w.process(iid) == "done"
    assert w.process(iid) == "duplicate"
    assert len(pacs.files) == 3


def test_rejection_is_recorded(settings):
    pacs = FakeOrthanc()
    ds = make_cxr(view="LL")
    iid = pacs.add(ds)
    w = Worker(settings, model=FakeModel(), orthanc=pacs)
    assert w.process(iid) == "rejected"
    assert events(w, ds.SOPInstanceUID) == ["RECEIVED", "REJECTED"]
    assert "lateral" in w.db.execute("SELECT reject_reason FROM jobs").fetchone()[0]
    assert len(pacs.files) == 1                                     # nothing written back


def test_pacs_outage_retries_then_succeeds(settings):
    pacs = FakeOrthanc()
    ds = make_cxr()
    pacs.add(ds)
    pacs.fail_uploads = 1
    w = Worker(settings, model=FakeModel(), orthanc=pacs)
    w.poll_once()
    assert w.db.execute("SELECT status FROM jobs").fetchone()[0] == "failed"
    w.poll_once()                                                    # inside the backoff window: no retry
    assert w.db.execute("SELECT status FROM jobs").fetchone()[0] == "failed"
    w.db.execute("UPDATE jobs SET last_attempt_at = last_attempt_at - 60")   # backoff elapsed
    w.poll_once()
    row = w.db.execute("SELECT status, attempts FROM jobs").fetchone()
    assert tuple(row) == ("done", 2)
    assert events(w, ds.SOPInstanceUID) == ["RECEIVED", "SCORED", "FAILED", "SCORED", "RESULT_STORED"]


def test_gives_up_after_max_attempts(settings):
    pacs = FakeOrthanc()
    pacs.add(make_cxr())
    pacs.fail_uploads = 99
    w = Worker(settings, model=FakeModel(), orthanc=pacs)
    for _ in range(6):
        w.poll_once()
        w.db.execute("UPDATE jobs SET last_attempt_at = last_attempt_at - 60")
    assert tuple(w.db.execute("SELECT status, attempts FROM jobs").fetchone()) == ("failed", settings.max_attempts)
