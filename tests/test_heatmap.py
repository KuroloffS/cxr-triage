import numpy as np

from triage.dicom_out import heat_peaks, overlay


def blob(cx: float, cy: float, sigma: float, amp: float = 1.0, size: int = 512) -> np.ndarray:
    yy, xx = np.mgrid[:size, :size]
    return (amp * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * sigma ** 2))).astype(np.float32)


def near(pt, x, y, tol=4):
    return abs(pt[0] - x) <= tol and abs(pt[1] - y) <= tol


def test_peaks_come_strongest_first():
    heat = np.maximum(blob(150, 300, 30, 0.8), blob(400, 120, 30))
    (a, b) = heat_peaks(heat)
    assert near(a, 400, 120) and near(b, 150, 300)
    assert a[2] > b[2]


def test_weak_peaks_and_empty_maps_give_no_points():
    heat = np.maximum(blob(150, 300, 30), blob(400, 120, 30, 0.3))      # second one is under 60% of the peak
    assert len(heat_peaks(heat)) == 1
    assert heat_peaks(np.zeros((64, 64), np.float32)) == []


def test_flat_top_is_one_peak_at_its_centre():
    heat = np.zeros((400, 400), np.float32)
    heat[100:200, 220:300] = 1
    (pt,) = heat_peaks(heat)
    assert near(pt, 260, 150)


def test_overlay_marks_a_spot_not_the_whole_chest():
    display = np.full((512, 512), 128, np.uint8)
    out = overlay(display, blob(380, 380, 40), ["Priority: URGENT"], label="Mass 0.69")
    touched = (out != 128).any(axis=2)
    assert touched[380, 380]                     # the peak is marked
    assert not touched[250:, :330].any()         # moderate activation (heat 0.2 to 0.5) stays grey
    assert touched[250:].mean() < 0.08
