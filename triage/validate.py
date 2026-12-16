"""Input gate: only score images the model was built for.

A real deployment rejects loudly rather than scoring a lateral view, a knee,
or a CT localiser. Every rejection is recorded in the audit log with its reason.
"""
from __future__ import annotations

from pydicom.dataset import Dataset

from .config import Settings


def is_own_output(ds: Dataset, s: Settings) -> bool:
    return str(ds.get("Manufacturer", "")) == s.manufacturer


def check(ds: Dataset, s: Settings) -> str | None:
    """Return a rejection reason, or None when the image is acceptable."""
    modality = str(ds.get("Modality", "")).upper()
    if modality not in s.accepted_modalities:
        return f"modality {modality or 'missing'} not in {s.accepted_modalities}"

    body = str(ds.get("BodyPartExamined", "")).upper()
    if body and body != "CHEST":
        return f"body part {body} is not CHEST"

    view = str(ds.get("ViewPosition", "")).upper()
    if view and view not in s.accepted_views:
        return f"view {view} not in {s.accepted_views} (lateral views are not supported)"

    if "PixelData" not in ds:
        return "no pixel data"

    pi = str(ds.get("PhotometricInterpretation", ""))
    if pi not in ("MONOCHROME1", "MONOCHROME2"):
        return f"photometric interpretation {pi} is not greyscale"

    if int(ds.get("NumberOfFrames", 1) or 1) != 1:
        return "multi-frame images are not supported"

    rows, cols = int(ds.get("Rows", 0)), int(ds.get("Columns", 0))
    if min(rows, cols) < 256:
        return f"image too small ({rows}x{cols})"
    return None
