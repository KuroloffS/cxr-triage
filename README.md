# Chest X-ray triage behind a DICOM server

A small version of the imaging-AI workflow a hospital runs. Images arrive at a
DICOM server, a model scores each one, and the results go back into the same
study as DICOM objects (a heat map and a structured report). Each step is
written to a tamper-evident audit log. A worklist puts urgent studies first.

> Research and portfolio demo. Not a medical device, and not for clinical use. Do not send real patient data to it.

**Live demo:** https://OWNER.github.io/REPO/ is a static snapshot of a real run: the worklist, each study's heat map,
scores and audit trail, and the audit log as JSON. GitHub Pages serves it, so nothing runs behind it. The DICOM server,
the model and the DICOM viewer run when you start the stack yourself (below).

<p align="center"><img src="reports/heatmap_example.png" width="420" alt="Grad-CAM heat map with its peak ringed, stored as a DICOM Secondary Capture"></p>

```
 X-ray modality                 PACS (Orthanc)                    Triage worker
 scripts/send_studies.py ──C-STORE:4242──►  stores study  ──/changes feed──►  validate ─► DenseNet-121 ─► Grad-CAM
                                     ▲                                          │                 │
                                     └──── REST: Secondary Capture (heat map) ◄─┘                 │
                                     └──── REST: Basic Text SR (scores)       ◄───────────────────┘
                                                                                │
                                         triage.db: jobs, findings, hash-chained audit_log
                                                                                │
                                              FastAPI :8000  worklist · results · audit · /audit/verify
```

## What each part does

| Piece | File | Notes |
|---|---|---|
| DICOM server | `orthanc/orthanc.json` | Orthanc: DICOM on 4242, REST + viewer on 8042. Credentials come from the environment |
| Modality simulator | `scripts/send_studies.py` | Turns NIH PNGs plus CSV metadata into DICOM DX images and sends them with a C-STORE. UIDs are deterministic, so sending the same image again is harmless |
| Input gate | `triage/validate.py` | Accepts frontal chest DX/CR only. Lateral views, other body parts, other modalities, colour, multi-frame and tiny images are rejected, and each rejection is audited with its reason |
| Model | `triage/model.py` | torchxrayvision `densenet121-res224-nih`, a DenseNet-121 trained on NIH ChestX-ray14, with 14 findings. Grad-CAM is run on the top finding; the overlay colours only its strongest region and rings up to three peaks, the strongest labelled with the finding and score. The model version is the weights name plus a SHA-256 of the weights |
| Worker | `triage/worker.py` | Follows Orthanc's `/changes` feed and keeps its position on restart. One job per (SOPInstanceUID, model version), so replays are idempotent. Failures are retried with a backoff. It ignores the DICOM objects it wrote itself, and writes a heartbeat file for health checks |
| Results back into the PACS | `triage/dicom_out.py` | A **Secondary Capture** showing the heat map with burned-in text, plus a **Basic Text SR** with every score. Both go into a new series in the *same study*, reference the source image and carry the model version |
| Triage rule | `triage/worker.py:triage` | `URGENT` if a finding in `URGENT_FINDINGS` is over its threshold, `FLAGGED` if any other finding is, otherwise `ROUTINE` |
| Site calibration | `scripts/evaluate.py` → `triage/thresholds.json` | Per-finding thresholds set to a target specificity on one set of patients, then evaluated on a disjoint set. The file is ignored if it was made for a different model version |
| Audit log | `triage/audit.py` | Append-only: SQLite triggers block UPDATE and DELETE, and each record holds the SHA-256 of the one before it, so `/audit/verify` finds the first row that was altered. It stores UIDs and hashes, never patient names. API reads are audited as `VIEWED` |
| Web pages | `triage/web.py` | The landing page has the pipeline, live stats, the worklist (urgent first) and the input-gate rejections. The study page has the original image next to the heat map, score bars with the calibrated thresholds, the NIH reference label, the audit trail, and a link into the DICOM viewer |
| Static demo | `scripts/export_static.py` → `site/` | Saves the pages of a running stack as plain files: pages, JPEG images, and results and audit records as JSON. It also saves a snapshot, so the pages can be rendered again without the stack. GitHub Pages serves `site/` as the live demo |
| API | `triage/api.py` | `/worklist`, `/studies/{sop}`, `/studies/{sop}/image.png`, `/studies/{sop}/heatmap.png`, `/audit`, `/audit/verify`, `/stats`, `/health`, with OpenAPI docs at `/docs` |
| DICOM viewer | Orthanc Explorer 2 + Stone Web Viewer | Shows the original, the AI heat-map series and the SR report together, as a radiologist would see them |
| Production | `deploy/` | Caddy for automatic HTTPS, in **public read-only** mode (no login, writes refused at the proxy) or **private** mode (one login). The image is pinned, the DICOM port is on localhost only, and there are backups. It runs on x86 or ARM; see [docs/DEPLOY.md](docs/DEPLOY.md) for a free Oracle Cloud setup |
| CI/CD | `.github/workflows/` | Unit tests, then the full Docker stack with a DICOM smoke test, then a multi-arch (amd64 + arm64) image pushed to GHCR, a check that the ARM image runs the model, and a deploy over SSH. A separate workflow publishes `site/` on GitHub Pages |

Audit events for one image: `RECEIVED → SCORED → RESULT_STORED`, or `RECEIVED → REJECTED`,
or `… → FAILED → SCORED → RESULT_STORED` after a retry.

## Run it locally

Requires Docker and Python 3.12. The first build downloads about 1 GB, mostly CPU PyTorch.

```powershell
python -m venv .venv; .venv\Scripts\pip install -r requirements-dev.txt
docker compose up -d --build --wait
.venv\Scripts\python scripts\smoke_test.py                  # synthetic images, no dataset needed
```

Then, with real data:

```powershell
.venv\Scripts\python scripts\download_nih.py --archives 1   # ~2 GB: 4,999 images, labels and boxes
.venv\Scripts\python scripts\send_studies.py -n 25 --negative-controls
```

* http://localhost:8000 is the triage worklist, with urgent studies first. Click an accession number to open its study page.
* http://localhost:8042 is Orthanc (user `triage`, password `triage` for local dev only). Each study holds the original image, an *AI heat map* series and an *AI triage report* SR, and opens in the Stone Web Viewer.

## Evaluation (NIH archive 1, split by patient: 1,029 images for calibration, 971 for testing)

`python scripts/evaluate.py -n 2000 --specificity 0.95` sends the images through the same DICOM path the worker uses. The results are in [reports/eval.json](reports/eval.json).

| | Sensitivity | Specificity | Share flagged urgent |
|---|---|---|---|
| URGENT rule, checkpoint's default operating point | 0.958 | 0.371 | 70% |
| URGENT rule, calibrated to 95% specificity per finding | 0.545 | 0.827 | 25% |

Mean AUROC is 0.743. It ranges from Hernia at 0.94 and Cardiomegaly at 0.91 down to Fibrosis at 0.57. For the heat maps, the Grad-CAM peak lands inside the radiologist's box for 23.1% of the 39 boxes.

Read these as a check that the pipeline works, not as a validation:

* The labels were mined from reports by NLP, so they are noisy.
* The checkpoint was trained on NIH data.
* The image preprocessing (a percentile contrast stretch) differs from what the model was trained on, which probably costs some AUROC.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

There are 27 tests. They use an in-memory fake PACS and cover:

* the happy path, and the DICOM output (same study and patient, a reference to the source image, the model version)
* idempotent replay, rejection, and a PACS outage followed by a retry with backoff, then giving up after the retry limit
* calibrated thresholds, and that they are ignored for a different model version
* detection of audit tampering, and schema migration
* the heat-map peaks, and that the overlay marks a spot rather than tinting the whole chest
* that the HTML pages escape values taken from DICOM headers, and that the static pages link only to files

One test runs the real model.

## Configuration (env vars)

`ORTHANC_URL`, `ORTHANC_USER`, `ORTHANC_PASSWORD`, `TRIAGE_DB`, `POLL_SECONDS`,
`MAX_ATTEMPTS`, `RETRY_AFTER_SECONDS`, `MODEL_WEIGHTS`, `DEVICE`, `URGENT_FINDINGS` (comma list),
`FLAG_THRESHOLD`, `THRESHOLDS_FILE`, `ACCEPTED_MODALITIES`, `ACCEPTED_VIEWS`, `INSTITUTION_NAME`.

## What a hospital deployment would still need

* Send results to the reading PACS with a C-STORE (Orthanc `/modalities/{pacs}/store`), and a worklist priority over HL7 ORM or FHIR `ServiceRequest`
* Postgres instead of SQLite, several workers taking jobs with `SELECT … FOR UPDATE SKIP LOCKED`, and audit records shipped to WORM storage
* DICOM TLS, SSO (OIDC) in place of basic auth, and de-identification before images reach the AI service
* Drift monitoring (score distributions per site and scanner), a radiologist feedback loop, and validation on the site's own retrospective data
* DICOM SR TID 1500 (via highdicom) in place of Basic Text SR, so that viewers can parse the findings

## Data

The images and labels are from the NIH Clinical Center ChestX-ray dataset
(https://nihcc.app.box.com/v/ChestXray-NIHCC). They are downloaded by `scripts/download_nih.py` and never committed. The dataset should be cited as:

> Wang X, Peng Y, Lu L, Lu Z, Bagheri M, Summers RM. ChestX-ray8: Hospital-scale Chest X-ray Database and
> Benchmarks on Weakly-Supervised Classification and Localization of Common Thorax Diseases. CVPR 2017.

The model weights are from [torchxrayvision](https://github.com/mlmed/torchxrayvision) (Cohen et al.).
