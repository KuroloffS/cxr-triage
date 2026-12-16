"""Save the worklist and study pages of a running stack as a static site, for GitHub Pages.

The pages are rendered by the same code the API uses (triage/web.py), with links to files
instead of API routes. Results and audit records come from the API and the reference label
from Orthanc, as on the live study page. The images are read through the API, so the
export shows up in each study's audit trail as VIEWED by "static-export".

    docker compose up -d --wait                   # a stack that has scored some studies
    python scripts/export_static.py               # -> site/

Everything the pages show is also saved to site/json/snapshot.json, so they can be
rendered again later without the stack (the Pages workflow does this to add the repo link):

    python scripts/export_static.py --render-only --repo-url https://github.com/OWNER/REPO

The output folder is replaced on each export. A folder this script did not make is never touched.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from triage import web  # noqa: E402
from triage.config import settings  # noqa: E402

ACTOR = "static-export"
MARKER = ".static-export"
SNAPSHOT = "json/snapshot.json"
LINKS = web.Links(static=True)          # file layout; the repo link only matters when rendering


def write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    elif isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")


def jpeg(png: bytes, quality: int = 85) -> bytes:
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return buf.tobytes()


def fresh_dir(out: Path) -> None:
    if out.exists():
        if any(out.iterdir()) and not (out / MARKER).exists():
            raise SystemExit(f"{out} exists and was not made by this script; pick another --out")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    write(out / MARKER, "Made by scripts/export_static.py, which replaces this folder on each export.\n")


def export(api: str, out: Path, eval_report: Path) -> None:
    """Pull results, images and audit records from a running stack into `out`."""
    import requests

    from triage.orthanc_client import Orthanc
    from triage.thresholds import load_thresholds

    http = requests.Session()
    http.headers["X-User"] = ACTOR

    def get(path: str, **params: Any) -> requests.Response:
        r = http.get(api.rstrip("/") + path, params=params, timeout=60)
        r.raise_for_status()
        return r

    jobs = get("/worklist", status="done", limit=1000).json()
    if not jobs:
        raise SystemExit("no scored studies yet: send some with scripts/send_studies.py")
    rejected = sorted(get("/worklist", status="rejected", limit=1000).json(),
                      key=lambda j: j["received_at"], reverse=True)[:50]
    failed = len(get("/worklist", status="failed", limit=1000).json())
    model = jobs[0]["model_version"]
    thresholds, calibration = load_thresholds(settings, model)
    fresh_dir(out)

    # Images first: reading them is audited, so the trails saved below already show it.
    for j in jobs:
        for kind in ("image", "heatmap"):
            write(out / LINKS.picture(j["sop_uid"], kind), jpeg(get(f"/studies/{j['sop_uid']}/{kind}.png").content))

    orthanc = Orthanc(settings)
    references, trails = {}, {}
    for j in jobs:
        sop = j["sop_uid"]
        trails[sop] = get("/audit", sop_uid=sop).json()
        try:
            comments = str(orthanc.instance_tags(j["orthanc_instance"]).get("ImageComments", ""))
        except requests.RequestException as e:
            print(f"no reference label for {j['accession']}: {e}", file=sys.stderr)
            comments = ""
        references[sop] = comments.removeprefix("NIH labels:").strip() or None
        write(out / LINKS.result(sop), j)
        write(out / LINKS.trail(sop), trails[sop])

    chain = get("/audit/verify").json()
    write(out / LINKS.verify(), chain)
    write(out / "json/audit.json", get("/audit", limit=5000).json())
    if eval_report.exists():
        shutil.copyfile(eval_report, out / "json/eval.json")
    write(out / SNAPSHOT, {
        "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": model, "thresholds": thresholds, "calibration": calibration,
        "jobs": jobs, "rejected": rejected, "failed": failed, "chain": chain,
        "references": references, "trails": trails,
    })


def render(out: Path, repo_url: str) -> None:
    """Write the HTML pages from the saved snapshot."""
    snap = json.loads((out / SNAPSHOT).read_text(encoding="utf-8"))
    links = web.Links(repo_url=repo_url, static=True)
    for j in snap["jobs"]:
        sop = j["sop_uid"]
        write(out / links.study(sop), web.study_page(j, snap["thresholds"], snap["references"].get(sop),
                                                     snap["trails"][sop], links))
    taken = datetime.fromisoformat(snap["taken_at"]).strftime("%d %b %Y")
    write(out / links.home(), web.landing(snap["jobs"], snap["rejected"], snap["failed"], snap["chain"],
                                          snap["model"], snap["calibration"], links, read_only=True, snapshot=taken))
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"{len(snap['jobs'])} studies, {len(snap['rejected'])} rejected, audit chain "
          f"{'intact' if snap['chain']['ok'] else 'BROKEN'} ({snap['chain']['records']} records) "
          f"-> {out}/ ({size / 1e6:.1f} MB)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--api", default="http://localhost:8000", help="the triage API of the running stack")
    ap.add_argument("--out", type=Path, default=Path("site"))
    ap.add_argument("--repo-url", default=settings.repo_url, help="linked as 'Source code' on every page")
    ap.add_argument("--eval", type=Path, default=Path("reports/eval.json"), help="copied in as json/eval.json")
    ap.add_argument("--render-only", action="store_true", help="re-render the pages from the saved snapshot")
    args = ap.parse_args()
    if not args.render_only:
        export(args.api, args.out, args.eval)
    render(args.out, args.repo_url)


if __name__ == "__main__":
    main()
