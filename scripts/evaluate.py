"""Site calibration + evaluation of the deployed model, through the same DICOM path the worker uses.

1. Score a sample of NIH frontal images (PNG -> DICOM -> model, as in production).
2. Split by *patient* into a calibration half and a test half (no patient in both).
3. Calibration: per finding, pick the score threshold that gives the target
   specificity on the calibration half -> triage/thresholds.json (tied to the model version).
4. Test half: AUROC per finding, and sensitivity / specificity / flag rate of the
   URGENT rule with the checkpoint's default operating point vs the calibrated one.
5. Heat-map pointing game: does the Grad-CAM peak land in the radiologist box
   (BBox_List_2017.csv)?

Caveat: this checkpoint was trained on NIH, so the AUROCs are optimistic. A real site
would calibrate and validate on its own retrospective studies before go-live.

    python scripts/evaluate.py -n 2000 --specificity 0.95
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.send_studies import build  # noqa: E402
from triage.config import settings  # noqa: E402
from triage.model import HEATMAP_METHOD, TriageModel  # noqa: E402
from triage.worker import triage  # noqa: E402


def score_images(model: TriageModel, pngs: list[Path], rows: dict, cache: Path, peaks_for: set[str]) -> dict:
    """Run the model once per image. Scores are cached per model version, heat-map peaks
    per heat-map method too; a new method re-runs only the images in `peaks_for`."""
    data = json.loads(cache.read_text()) if cache.exists() else {}
    if data.get("model") != model.version:
        data = {"model": model.version, "images": {}}
    if data.get("heatmap") != HEATMAP_METHOD:
        for entry in data["images"].values():
            entry.pop("peak", None)
        data["heatmap"] = HEATMAP_METHOD
    done = data["images"]
    todo = [p for p in pngs if p.name not in done or (p.name in peaks_for and "peak" not in done[p.name])]
    for i, p in enumerate(todo):
        pred = model.predict(build(p, rows[p.name]))
        cy, cx = np.unravel_index(np.argmax(pred.heatmap), pred.heatmap.shape)
        data["images"][p.name] = {"scores": pred.scores, "peak": [int(cx), int(cy)]}
        if i % 100 == 0:
            print(f"scored {i}/{len(todo)}", flush=True)
            cache.write_text(json.dumps(data))
    cache.write_text(json.dumps(data))
    return data["images"]


def urgent_metrics(names, results, rows, thresholds) -> dict:
    pred = np.array([triage(results[n]["scores"], settings, thresholds)[0] == "URGENT" for n in names])
    truth = np.array([bool(set(rows[n]["Finding Labels"].split("|")) & set(settings.urgent_findings)) for n in names])
    return {
        "sensitivity": round(float((pred & truth).sum() / max(truth.sum(), 1)), 3),
        "specificity": round(float((~pred & ~truth).sum() / max((~truth).sum(), 1)), 3),
        "flag_rate": round(float(pred.mean()), 3),
        "positives": int(truth.sum()),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=Path("data/nih"))
    ap.add_argument("-n", type=int, default=2000)
    ap.add_argument("--specificity", type=float, default=0.95, help="target per-finding specificity")
    ap.add_argument("--out", type=Path, default=Path("reports/eval.json"))
    ap.add_argument("--thresholds-out", type=Path, default=settings.thresholds_file)
    args = ap.parse_args()

    rows = {r["Image Index"]: r for r in csv.DictReader(open(args.data / "Data_Entry_2017_v2020.csv", newline=""))}
    boxes = defaultdict(list)
    for r in csv.DictReader(open(args.data / "BBox_List_2017.csv", newline="")):
        boxes[r["Image Index"]].append((r["Finding Label"], *(float(r[k]) for k in ("Bbox [x", "y", "w", "h]"))))

    frontal = sorted(p for p in (args.data / "images").glob("*.png")
                     if p.name in rows and rows[p.name]["View Position"] in ("PA", "AP"))
    random.Random(0).shuffle(frontal)
    sample = frontal[: args.n] + [p for p in frontal[args.n:] if p.name in boxes]

    model = TriageModel(settings.model_weights)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    results = score_images(model, sample, rows, args.out.with_name("scores_cache.json"), set(boxes))

    # Patient-level split of the random sample.
    names = [p.name for p in frontal[: args.n]]
    patients = sorted({rows[n]["Patient ID"] for n in names})
    random.Random(1).shuffle(patients)
    calib_pids = set(patients[: len(patients) // 2])
    calib = [n for n in names if rows[n]["Patient ID"] in calib_pids]
    test = [n for n in names if rows[n]["Patient ID"] not in calib_pids]

    def has(n, f):
        return f in rows[n]["Finding Labels"].split("|")

    findings = list(results[names[0]]["scores"])
    thresholds = {}
    for f in findings:
        neg = [results[n]["scores"][f] for n in calib if not has(n, f)]
        thresholds[f] = round(float(np.quantile(neg, args.specificity)), 4)

    auroc = {}
    for f in findings:
        y = [int(has(n, f)) for n in test]
        if 0 < sum(y) < len(y):
            auroc[f] = round(roc_auc_score(y, [results[n]["scores"][f] for n in test]), 3)

    hits = []
    for name, bl in boxes.items():
        if "peak" in results.get(name, {}):
            cx, cy = results[name]["peak"]
            hits += [x <= cx <= x + w and y <= cy <= y + h for (_, x, y, w, h) in bl]

    report = {
        "model": model.version,
        "split": {"calibration_images": len(calib), "test_images": len(test), "by": "patient"},
        "auroc_test": dict(sorted(auroc.items(), key=lambda kv: -kv[1])),
        "auroc_mean": round(float(np.mean(list(auroc.values()))), 3),
        "urgent_rule_test": {
            "default_operating_point": urgent_metrics(test, results, rows, {}),
            f"calibrated_spec_{args.specificity}": urgent_metrics(test, results, rows, thresholds),
        },
        "pointing_game": {"boxes": len(hits), "hit_rate": round(float(np.mean(hits)), 3) if hits else None,
                          "note": "Grad-CAM of the top-scoring finding; chance is roughly box area / image area"},
    }
    args.out.write_text(json.dumps(report, indent=2))
    args.thresholds_out.write_text(json.dumps({
        "model_version": model.version, "target_specificity": args.specificity,
        "calibration_images": len(calib), "thresholds": thresholds}, indent=2))
    print(json.dumps(report, indent=2))
    print(f"thresholds -> {args.thresholds_out}")


if __name__ == "__main__":
    main()
