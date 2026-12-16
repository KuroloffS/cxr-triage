"""End-to-end smoke test of a running stack. No dataset needed: it sends synthetic images.

Checks the whole workflow, not the model:
  1. a frontal chest DICOM sent by C-STORE is scored, and its heat map + SR land in the same study,
  2. a lateral view is rejected by the input gate,
  3. the heat map is served, and the audit chain verifies.

    python scripts/smoke_test.py                                   # dev stack on localhost
    python scripts/smoke_test.py --api https://triage.example.org --auth radiologist:PASSWORD
        (DICOM still goes to localhost:4242: open an SSH tunnel first, see docs/DEPLOY.md)
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np
import requests
import urllib3
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid
from pynetdicom import AE
from pynetdicom.sop_class import DigitalXRayImageStorageForPresentation


def synthetic_cxr(view: str) -> FileDataset:
    """A chest-like greyscale image: dark lung fields, bright mediastinum and border."""
    size = 1024
    yy, xx = np.mgrid[:size, :size] / size
    img = 0.75 - 0.45 * (np.exp(-((xx - 0.3) ** 2 / 0.02 + (yy - 0.5) ** 2 / 0.08))
                         + np.exp(-((xx - 0.7) ** 2 / 0.02 + (yy - 0.5) ** 2 / 0.08)))
    img += np.random.default_rng(0).normal(0, 0.02, img.shape)
    pixels = (np.clip(img, 0, 1) * 255).astype(np.uint8)

    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = DigitalXRayImageStorageForPresentation
    fm.MediaStorageSOPInstanceUID = generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=fm, preamble=b"\0" * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = fm.MediaStorageSOPClassUID, fm.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = generate_uid(), generate_uid()
    ds.PatientID, ds.PatientName = "SMOKE0001", "SMOKE^TEST"
    ds.AccessionNumber = f"SMOKE{int(time.time())}"
    ds.StudyDate = time.strftime("%Y%m%d")
    ds.Modality, ds.BodyPartExamined, ds.ViewPosition = "DX", "CHEST", view
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.Rows = ds.Columns = size
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit, ds.PixelRepresentation = 7, 0
    ds.PixelData = pixels.tobytes()
    return ds


def send(datasets: list[FileDataset], host: str, port: int, aet: str) -> None:
    ae = AE(ae_title="SMOKE_TEST")
    ae.add_requested_context(DigitalXRayImageStorageForPresentation, ExplicitVRLittleEndian)
    assoc = ae.associate(host, port, ae_title=aet)
    if not assoc.is_established:
        raise SystemExit(f"FAIL: cannot associate with {aet}@{host}:{port}")
    try:
        for ds in datasets:
            status = assoc.send_c_store(ds)
            if getattr(status, "Status", None) != 0:
                raise SystemExit(f"FAIL: C-STORE returned {status}")
    finally:
        assoc.release()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--auth", help="user:password for the HTTPS login")
    ap.add_argument("--insecure", action="store_true", help="accept a self-signed certificate")
    ap.add_argument("--dicom-host", default="localhost")
    ap.add_argument("--dicom-port", type=int, default=4242)
    ap.add_argument("--aet", default="ORTHANC")
    ap.add_argument("--timeout", type=float, default=180)
    args = ap.parse_args()

    http = requests.Session()
    if args.auth:
        http.auth = tuple(args.auth.split(":", 1))
    if args.insecure:
        http.verify = False
        urllib3.disable_warnings()
    http.headers["X-User"] = "smoke-test"

    def get(path: str, **kw) -> requests.Response:
        r = http.get(args.api.rstrip("/") + path, timeout=30, **kw)
        r.raise_for_status()
        return r

    deadline = time.time() + args.timeout
    while True:                                  # wait for the whole stack to be up
        try:
            h = get("/health").json()
            if h["status"] == "ok":
                break
        except requests.RequestException as e:
            h = repr(e)
        if time.time() > deadline:
            raise SystemExit(f"FAIL: stack not healthy: {h}")
        time.sleep(3)
    print("health ok:", h)

    frontal, lateral = synthetic_cxr("PA"), synthetic_cxr("LL")
    send([frontal, lateral], args.dicom_host, args.dicom_port, args.aet)
    print("sent 2 images by C-STORE")

    job = rejected = None
    while time.time() < deadline and not (job and rejected):
        job = next((j for j in get("/worklist", params={"status": "done", "limit": 1000}).json()
                    if j["sop_uid"] == frontal.SOPInstanceUID), None)
        rejected = next((j for j in get("/worklist", params={"status": "rejected", "limit": 1000}).json()
                         if j["sop_uid"] == lateral.SOPInstanceUID), None)
        time.sleep(2)

    failures = []
    if not job:
        failures.append("frontal image was not scored in time")
    else:
        print(f"scored: priority={job['priority']} top={job['top_finding']} {job['top_score']:.2f} "
              f"latency={job['latency_ms']:.0f} ms")
        if not (job["heatmap_instance"] and job["sr_instance"]):
            failures.append("results were not written back to the PACS")
        png = get(f"/studies/{frontal.SOPInstanceUID}/heatmap.png")
        if not png.content.startswith(b"\x89PNG"):
            failures.append("heat map is not a PNG")
        events = [e["event"] for e in get("/audit", params={"sop_uid": frontal.SOPInstanceUID}).json()]
        if events[:3] != ["RECEIVED", "SCORED", "RESULT_STORED"]:
            failures.append(f"unexpected audit trail {events}")
    if not rejected or "lateral" not in (rejected.get("reject_reason") or ""):
        failures.append(f"lateral view was not rejected: {rejected}")
    else:
        print("rejected:", rejected["reject_reason"])

    chain = get("/audit/verify").json()
    print("audit chain:", chain)
    if not chain["ok"]:
        failures.append("audit chain broken")

    for f in failures:
        print("FAIL:", f)
    print("SMOKE TEST", "FAILED" if failures else "PASSED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
