"""Act as an X-ray modality: wrap NIH PNGs as DICOM DX images and C-STORE them to the DICOM server.

NIH ChestX-ray14 ships PNGs plus a CSV of patient age/sex/view. This builds a
proper DICOM object from each (deterministic UIDs, so re-sending is idempotent)
and pushes it over the DICOM network protocol, exactly as a modality would.

    python scripts/send_studies.py --images data/nih/images --csv data/nih/Data_Entry_2017_v2020.csv -n 20
    python scripts/send_studies.py ... --negative-controls     # also send a lateral and a knee: should be rejected
"""
from __future__ import annotations

import argparse
import csv
import random
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from PIL import Image
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid
from pynetdicom import AE
from pynetdicom.sop_class import DigitalXRayImageStorageForPresentation

ROOT_PREFIX = "1.2.826.0.1.3680043.10.1234."   # demo UID root


def uid(*parts: str) -> str:
    return generate_uid(prefix=ROOT_PREFIX, entropy_srcs=list(parts))


def build(png: Path, meta: dict[str, str], view_override: str | None = None,
          body_override: str | None = None) -> FileDataset:
    img = np.asarray(Image.open(png).convert("L"), dtype=np.uint8)
    idx = png.name
    pid, follow = meta["Patient ID"], meta["Follow-up #"]
    study_date = date(2017, 1, 1) + timedelta(days=int(follow) * 30)

    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = DigitalXRayImageStorageForPresentation
    fm.MediaStorageSOPInstanceUID = uid(idx, "sop", view_override or "", body_override or "")
    fm.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=fm, preamble=b"\0" * 128)
    ds.SOPClassUID = fm.MediaStorageSOPClassUID
    ds.SOPInstanceUID = fm.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = uid(pid, follow, "study", view_override or "", body_override or "")
    ds.SeriesInstanceUID = uid(idx, "series", view_override or "", body_override or "")
    ds.PatientName = f"NIH^{pid}"
    ds.PatientID = f"NIH{int(pid):05d}"
    ds.PatientSex = meta.get("Patient Sex") or meta.get("Patient Gender", "")
    ds.PatientAge = f"{int(meta['Patient Age']):03d}Y"
    ds.AccessionNumber = idx.replace(".png", "").replace("_", "")
    ds.StudyDate = ds.SeriesDate = ds.ContentDate = study_date.strftime("%Y%m%d")
    ds.StudyTime = ds.SeriesTime = ds.ContentTime = "120000"
    ds.StudyID = follow
    ds.StudyDescription = "XR CHEST 1 VIEW"
    # Ground truth rides along for the demo's study page; the model never reads it.
    ds.ImageComments = f"NIH labels: {meta['Finding Labels'].replace('|', ', ')}"
    ds.ReferringPhysicianName = ""
    ds.Modality = "DX"
    ds.Manufacturer = "NIH-CXR14-replay"
    ds.BodyPartExamined = body_override or "CHEST"
    ds.ViewPosition = view_override or meta["View Position"]
    ds.SeriesNumber = 1
    ds.InstanceNumber = 1
    ds.ImageType = ["ORIGINAL", "PRIMARY"]
    ds.PresentationIntentType = "FOR PRESENTATION"
    ds.PatientOrientation = ["L", "F"]
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows, ds.Columns = img.shape
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.PixelData = img.tobytes()
    return ds


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", type=Path, default=Path("data/nih/images"))
    ap.add_argument("--csv", type=Path, default=Path("data/nih/Data_Entry_2017_v2020.csv"))
    ap.add_argument("-n", type=int, default=20, help="number of images to send")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=4242)
    ap.add_argument("--aet", default="ORTHANC", help="called AE title")
    ap.add_argument("--negative-controls", action="store_true")
    args = ap.parse_args()

    rows = {r["Image Index"]: r for r in csv.DictReader(open(args.csv, newline=""))}
    pngs = sorted(p for p in args.images.glob("*.png") if p.name in rows)
    random.Random(args.seed).shuffle(pngs)
    pngs = pngs[: args.n]

    datasets = [(p.name, build(p, rows[p.name])) for p in pngs]
    if args.negative_controls and pngs:
        datasets.append((f"{pngs[0].name} [as lateral]", build(pngs[0], rows[pngs[0].name], view_override="LL")))
        datasets.append((f"{pngs[0].name} [as knee]", build(pngs[0], rows[pngs[0].name], body_override="KNEE")))

    ae = AE(ae_title="CXR_MODALITY")
    ae.add_requested_context(DigitalXRayImageStorageForPresentation, ExplicitVRLittleEndian)
    assoc = ae.associate(args.host, args.port, ae_title=args.aet)
    if not assoc.is_established:
        raise SystemExit(f"could not associate with {args.aet}@{args.host}:{args.port}")
    try:
        for name, ds in datasets:
            status = assoc.send_c_store(ds)
            code = getattr(status, "Status", None)
            label = rows.get(name.split(" ")[0], {}).get("Finding Labels", "")
            print(f"{'OK ' if code == 0 else 'ERR'} 0x{code or 0:04X}  {name:32s} truth: {label}")
    finally:
        assoc.release()


if __name__ == "__main__":
    main()
