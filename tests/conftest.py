from __future__ import annotations

import dataclasses
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.filebase import DicomBytesIO
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from triage.config import Settings
from triage.model import Prediction


def make_cxr(view: str = "PA", modality: str = "DX", body: str = "CHEST", size: int = 512) -> FileDataset:
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.1.1"
    fm.MediaStorageSOPInstanceUID = generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=fm, preamble=b"\0" * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = fm.MediaStorageSOPClassUID, fm.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = generate_uid(), generate_uid()
    ds.PatientID, ds.PatientName, ds.AccessionNumber = "P001", "TEST^PATIENT", "ACC1"
    ds.Modality, ds.BodyPartExamined, ds.ViewPosition = modality, body, view
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.Rows = ds.Columns = size
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit, ds.PixelRepresentation = 7, 0
    yy, xx = np.mgrid[:size, :size]
    ds.PixelData = ((np.sin(xx / 20) + np.cos(yy / 30) + 2) * 60).astype(np.uint8).tobytes()
    return ds


def to_bytes(ds: FileDataset) -> bytes:
    buf = DicomBytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


class FakeOrthanc:
    """In-memory stand-in for the REST API the worker uses."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.changes_list: list[dict] = []
        self.series: dict[str, list[str]] = {}
        self.fail_uploads = 0

    def add(self, ds: FileDataset) -> str:
        iid = f"inst-{len(self.files)}"
        self.files[iid] = to_bytes(ds)
        sid = f"series-{len(self.series)}"
        self.series[sid] = [iid]
        self.changes_list.append({"Seq": len(self.changes_list) + 1, "ChangeType": "StableSeries", "ID": sid})
        return iid

    def changes(self, since: int, limit: int = 100) -> dict:
        new = [c for c in self.changes_list if c["Seq"] > since][:limit]
        return {"Changes": new, "Last": new[-1]["Seq"] if new else since, "Done": True}

    def series_instances(self, sid: str) -> list[str]:
        return self.series[sid]

    def instance_file(self, iid: str) -> bytes:
        return self.files[iid]

    def upload(self, data: bytes) -> str:
        if self.fail_uploads:
            self.fail_uploads -= 1
            raise ConnectionError("PACS unavailable")
        import pydicom
        return self.add(pydicom.dcmread(BytesIO(data)))

    def system(self) -> dict:
        return {"Name": "fake"}


class FakeModel:
    version = "fake@000000000000"

    def __init__(self, scores: dict[str, float] | None = None):
        self.scores = scores or {"Pneumothorax": 0.8, "Nodule": 0.3, "Effusion": 0.1}

    def predict(self, ds) -> Prediction:
        h, w = int(ds.Rows), int(ds.Columns)
        heat = np.zeros((h, w), np.float32)
        heat[h // 4: h // 2, w // 4: w // 2] = 1
        top = max(self.scores, key=self.scores.get)
        return Prediction(dict(self.scores), heat, top, np.zeros((h, w), np.uint8))


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return dataclasses.replace(Settings(), db_path=tmp_path / "t.db", thresholds_file=tmp_path / "none.json")
