"""DenseNet-121 trained on NIH ChestX-ray14 (torchxrayvision weights) plus Grad-CAM.

The weights are the published `densenet121-res224-nih` checkpoint, trained on the
same NIH dataset this demo ingests. Outputs pass through the checkpoint's
operating-point calibration, so 0.5 means "at the model's chosen threshold".
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

import cv2
import numpy as np
import torch
import torchxrayvision as xrv
from pydicom.dataset import Dataset
from pydicom.pixels import apply_modality_lut, apply_voi_lut

INPUT_SIZE = 224
# Changes whenever the heat-map computation does, so cached evaluation peaks get recomputed.
HEATMAP_METHOD = "gradcam-norm5-v2"


@dataclass
class Prediction:
    scores: dict[str, float]          # finding -> calibrated score in [0, 1]
    heatmap: np.ndarray               # float32 [0,1], same shape as `display`
    heatmap_finding: str
    display: np.ndarray               # uint8 greyscale image the heat map is aligned to


def dicom_to_uint8(ds: Dataset) -> np.ndarray:
    """Pixel data -> display-ready 8-bit greyscale, bright bone (MONOCHROME2)."""
    arr = apply_modality_lut(ds.pixel_array, ds)
    if "WindowCenter" in ds or "VOILUTSequence" in ds:
        arr = apply_voi_lut(arr, ds)
    arr = arr.astype(np.float32)
    lo, hi = np.percentile(arr, [0.5, 99.5])
    arr = np.clip((arr - lo) / max(hi - lo, 1e-6), 0, 1)
    if str(ds.get("PhotometricInterpretation")) == "MONOCHROME1":
        arr = 1.0 - arr
    return (arr * 255).astype(np.uint8)


def _center_square(img: np.ndarray) -> tuple[np.ndarray, tuple[int, int, int]]:
    h, w = img.shape
    side = min(h, w)
    y, x = (h - side) // 2, (w - side) // 2
    return img[y:y + side, x:x + side], (y, x, side)


class TriageModel:
    def __init__(self, weights: str = "densenet121-res224-nih", device: str = "cpu"):
        self.device = torch.device(device)
        self.net = xrv.models.DenseNet(weights=weights).to(self.device).eval()
        self.weights = weights
        # Real pathologies only: the 18-way head leaves blanks for labels NIH lacks.
        self.labels = {i: p for i, p in enumerate(self.net.pathologies) if p}
        self.version = f"{weights}@{self._fingerprint()}"

    def _fingerprint(self) -> str:
        h = hashlib.sha256()
        for k, v in sorted(self.net.state_dict().items()):
            h.update(k.encode())
            h.update(v.detach().cpu().numpy().tobytes())
        return h.hexdigest()[:12]

    def predict(self, ds: Dataset) -> Prediction:
        display = dicom_to_uint8(ds)
        square, _ = _center_square(display)
        small = cv2.resize(square, (INPUT_SIZE, INPUT_SIZE), interpolation=cv2.INTER_AREA)
        x = xrv.datasets.normalize(small.astype(np.float32), 255)   # -> [-1024, 1024]
        x = torch.from_numpy(x)[None, None].to(self.device)

        acts: dict[str, torch.Tensor] = {}

        def hook(_m, _i, out):
            out.retain_grad()
            acts["a"] = out

        handle = self.net.features.register_forward_hook(hook)
        try:
            out = self.net(x)[0]
            scores = {name: float(out[i].detach()) for i, name in self.labels.items()}
            top_idx = max(self.labels, key=lambda i: float(out[i].detach()))
            self.net.zero_grad()
            out[top_idx].backward()
        finally:
            handle.remove()

        a, g = acts["a"], acts["a"].grad                           # (1, C, 7, 7)
        weights = g.mean(dim=(2, 3), keepdim=True)
        cam = torch.relu((weights * a).sum(1))[0].detach().cpu().numpy()
        cam = cam / cam.max() if cam.max() > 0 else cam

        # Map the 7x7 map back onto the full image (it was computed on the centre square).
        # Cubic upsampling overshoots: rescale so the peak is exactly 1, rather than clipping,
        # which would leave a flat top with no single peak.
        _, (y, x0, side) = _center_square(display)
        up = np.maximum(cv2.resize(cam, (side, side), interpolation=cv2.INTER_CUBIC), 0)
        heat = np.zeros(display.shape, np.float32)
        heat[y:y + side, x0:x0 + side] = up / up.max() if up.max() > 0 else up

        return Prediction(scores=scores, heatmap=heat, heatmap_finding=self.labels[top_idx], display=display)
