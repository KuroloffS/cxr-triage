"""Per-finding thresholds from site calibration (scripts/evaluate.py -> triage/thresholds.json)."""
from __future__ import annotations

import json
import logging

from .config import Settings

log = logging.getLogger("triage.thresholds")


def load_thresholds(s: Settings, model_version: str) -> tuple[dict[str, float], str]:
    """Thresholds plus a description of their source; only used if calibrated for this exact model."""
    if not s.thresholds_file.exists():
        return {}, "default"
    cal = json.loads(s.thresholds_file.read_text())
    if cal.get("model_version") != model_version:
        log.warning("thresholds file is for %s, model is %s: using default threshold",
                    cal.get("model_version"), model_version)
        return {}, "default (version mismatch)"
    return cal["thresholds"], f"calibrated at {cal.get('target_specificity')} specificity on {cal.get('calibration_images')} images"
