"""Build the result objects that go back into the DICOM server.

* Secondary Capture: the radiograph with the Grad-CAM overlay burned in, in a new
  series of the same study, so it shows up next to the original in any viewer.
* Basic Text SR: the scores as a structured report the RIS/PACS can index.

Both are marked as AI output, carry the model version, and use our Manufacturer
so the worker never re-ingests them.
"""
from __future__ import annotations

from datetime import datetime

import cv2
import numpy as np
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.filebase import DicomBytesIO
from pydicom.sequence import Sequence
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from .config import Settings

SC_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.7"         # Secondary Capture Image Storage
BASIC_TEXT_SR = "1.2.840.10008.5.1.4.1.1.88.11"     # Basic Text SR Storage
DISCLAIMER = "AI TRIAGE AID - NOT FOR DIAGNOSIS"

# Copied from the source image so results file under the same patient and study.
PATIENT_STUDY_TAGS = [
    "PatientName", "PatientID", "PatientBirthDate", "PatientSex", "PatientAge",
    "StudyInstanceUID", "StudyDate", "StudyTime", "StudyID", "AccessionNumber",
    "ReferringPhysicianName", "StudyDescription",
]


def _base(src: Dataset, sop_class: str, modality: str, series_desc: str, series_number: int,
          s: Settings, model_version: str) -> FileDataset:
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=meta, preamble=b"\0" * 128)
    for tag in PATIENT_STUDY_TAGS:
        if tag in src:
            setattr(ds, tag, src.data_element(tag).value)

    ts = datetime.now()
    ds.SOPClassUID = sop_class
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SeriesInstanceUID = generate_uid()
    ds.Modality = modality
    ds.SeriesDescription = series_desc
    ds.SeriesNumber = series_number
    ds.InstanceNumber = 1
    ds.ContentDate = ts.strftime("%Y%m%d")
    ds.ContentTime = ts.strftime("%H%M%S")
    ds.Manufacturer = s.manufacturer
    ds.ManufacturerModelName = "CXR triage"
    ds.SoftwareVersions = model_version
    ds.InstitutionName = s.institution_name
    ds.SpecificCharacterSet = "ISO_IR 100"

    ref = Dataset()
    ref.ReferencedSOPClassUID = src.SOPClassUID
    ref.ReferencedSOPInstanceUID = src.SOPInstanceUID
    ds.ReferencedImageSequence = Sequence([ref])
    return ds


def _to_bytes(ds: FileDataset) -> bytes:
    buf = DicomBytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# The overlay colours only the strongest part of the Grad-CAM map and rings its peaks, so
# it points at a spot instead of tinting half the chest.
HOT = 0.65          # share of the peak activation where the colour starts
MAX_ALPHA = 0.5
FONT = cv2.FONT_HERSHEY_SIMPLEX


def heat_peaks(heat: np.ndarray, k: int = 3, min_rel: float = 0.6,
               min_dist: float = 0.15) -> list[tuple[int, int, float]]:
    """Up to k strongest local maxima of a heat map as (x, y, value), strongest first.

    Searched on a 256-px copy. A flat top counts as one peak at its centre, and a peak
    closer than `min_dist` x the image size to a stronger one is dropped.
    """
    if heat.size == 0 or heat.max() <= 0:
        return []
    h, w = heat.shape
    s = 256 / max(h, w)
    small = cv2.resize(heat.astype(np.float32), (max(1, round(w * s)), max(1, round(h * s))),
                       interpolation=cv2.INTER_AREA)
    win = int(min_dist * 256) | 1
    top = float(small.max())
    # The tolerance keeps resampling noise (0.99999994 next to 1.0) from splitting a flat top.
    is_max = (small >= cv2.dilate(small, np.ones((win, win), np.uint8)) - 1e-3 * top) & (small >= min_rel * top)
    n, labels, _, centres = cv2.connectedComponentsWithStats(is_max.astype(np.uint8), connectivity=8)
    found = sorted(((float(small[labels == i].max()), cx, cy) for i, (cx, cy) in enumerate(centres) if i),
                   reverse=True)
    kept: list[tuple[float, float, float]] = []
    for v, cx, cy in found:
        if all((cx - x) ** 2 + (cy - y) ** 2 >= (min_dist * 256) ** 2 for _, x, y in kept):
            kept.append((v, cx, cy))
    return [(int((cx + 0.5) / s), int((cy + 0.5) / s), round(v, 3)) for v, cx, cy in kept[:k]]


def _text(img: np.ndarray, text: str, org: tuple[int, int], size: float, colour, sc: float) -> None:
    cv2.putText(img, text, org, FONT, size, (0, 0, 0), int(5 * sc) + 1, cv2.LINE_AA)
    cv2.putText(img, text, org, FONT, size, colour, int(2 * sc) + 1, cv2.LINE_AA)


def overlay(display: np.ndarray, heat: np.ndarray, lines: list[str], label: str = "") -> np.ndarray:
    """RGB image: the radiograph, the hottest part of the heat map, ringed peaks and a text banner.

    The strongest peak carries `label` (e.g. "Mass 0.69"); weaker ones are numbered 2 and 3.
    """
    sc = max(display.shape) / 1024
    rgb = cv2.cvtColor(display, cv2.COLOR_GRAY2RGB).astype(np.float32)
    colour = cv2.cvtColor(cv2.applyColorMap((heat * 255).astype(np.uint8), cv2.COLORMAP_JET), cv2.COLOR_BGR2RGB)
    alpha = (np.clip((heat - HOT) / (1 - HOT), 0, 1) * MAX_ALPHA)[..., None]
    out = np.ascontiguousarray((rgb * (1 - alpha) + colour * alpha).astype(np.uint8))

    for i, (x, y, _) in enumerate(heat_peaks(heat)):
        r, th = int((34 if i == 0 else 24) * sc), int(3 * sc) + 1
        cv2.circle(out, (x, y), r, (0, 0, 0), th + 3, cv2.LINE_AA)
        cv2.circle(out, (x, y), r, (255, 255, 255), th, cv2.LINE_AA)
        cv2.circle(out, (x, y), int(7 * sc) + 1, (0, 0, 0), -1, cv2.LINE_AA)
        cv2.circle(out, (x, y), int(6 * sc), (255, 64, 64), -1, cv2.LINE_AA)
        text, size = (label or "1", 0.8 * sc) if i == 0 else (str(i + 1), 0.7 * sc)
        tw = cv2.getTextSize(text, FONT, size, int(2 * sc) + 1)[0][0]
        gap = int(8 * sc)
        tx = x + r + gap if x + r + gap + tw < out.shape[1] else x - r - gap - tw
        ty = min(max(y + int(9 * sc), int(30 * sc)), out.shape[0] - int(10 * sc))
        _text(out, text, (tx, ty), size, (255, 255, 255), sc)

    y0 = int(40 * sc)
    for i, text in enumerate([DISCLAIMER, *lines]):
        _text(out, text, (int(20 * sc), y0 + int(i * 38 * sc)), 0.9 * sc,
              (255, 80, 80) if i == 0 else (255, 255, 255), sc)
    return out


def heatmap_sc(src: Dataset, rgb: np.ndarray, s: Settings, model_version: str) -> bytes:
    ds = _base(src, SC_SOP_CLASS, "OT", f"AI heat map ({DISCLAIMER})", 9001, s, model_version)
    ds.ConversionType = "WSD"
    ds.BurnedInAnnotation = "YES"
    ds.ImageType = ["DERIVED", "SECONDARY"]
    ds.DerivationDescription = "Grad-CAM of chest radiograph triage model: strongest region and peak points"
    ds.SamplesPerPixel = 3
    ds.PhotometricInterpretation = "RGB"
    ds.PlanarConfiguration = 0
    ds.Rows, ds.Columns = rgb.shape[:2]
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.PixelData = np.ascontiguousarray(rgb).tobytes()
    return _to_bytes(ds)


def _code(value: str, scheme: str, meaning: str) -> Dataset:
    c = Dataset()
    c.CodeValue, c.CodingSchemeDesignator, c.CodeMeaning = value, scheme, meaning
    return c


def _text_item(rel: str, name: Dataset, text: str) -> Dataset:
    item = Dataset()
    item.RelationshipType = rel
    item.ValueType = "TEXT"
    item.ConceptNameCodeSequence = Sequence([name])
    item.TextValue = text[:1024]
    return item


def scores_sr(src: Dataset, scores: dict[str, float], priority: str, flagged: list[str],
              s: Settings, model_version: str) -> bytes:
    ds = _base(src, BASIC_TEXT_SR, "SR", "AI triage report", 9002, s, model_version)
    ds.CompletionFlag = "COMPLETE"
    ds.VerificationFlag = "UNVERIFIED"
    ds.ValueType = "CONTAINER"
    ds.ContinuityOfContent = "SEPARATE"
    ds.ConceptNameCodeSequence = Sequence([_code("18748-4", "LN", "Diagnostic imaging report")])

    finding_code = _code("121071", "DCM", "Finding")
    items = [
        _text_item("CONTAINS", _code("121106", "DCM", "Comment"), DISCLAIMER),
        _text_item("CONTAINS", _code("121071", "DCM", "Finding"),
                   f"Triage priority: {priority}. Flagged: {', '.join(flagged) or 'none'}."),
    ]
    for name, score in sorted(scores.items(), key=lambda kv: -kv[1]):
        items.append(_text_item("CONTAINS", finding_code, f"{name}: {score:.3f}"))
    items.append(_text_item("CONTAINS", _code("111003", "DCM", "Algorithm Version"), model_version))
    ds.ContentSequence = Sequence(items)
    return _to_bytes(ds)
