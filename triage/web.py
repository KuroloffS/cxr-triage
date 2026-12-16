"""Server-rendered pages: the worklist landing page and a per-study result page.

Plain HTML + CSS, no JavaScript and no external assets, so it works behind any
proxy and under a strict content-security policy. Every value that came from a
DICOM header or the database is escaped.

The same pages also render as a static snapshot (scripts/export_static.py): `Links`
decides whether a link is an API route or a file next to the page.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from urllib.parse import quote

PRIORITY_CLASS = {"URGENT": "urgent", "FLAGGED": "flagged", "ROUTINE": "routine"}

CSS = """
:root{--fg:#1d232b;--muted:#5d6875;--line:#e3e7ec;--bg:#f6f8fa;--card:#fff;--accent:#1f5fbf;
--urgent:#c62828;--flagged:#d9730d;--routine:#2e7d32}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--fg);background:var(--bg)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
header{background:#0f1b2d;color:#fff;padding:28px 0 24px}header a{color:#9cc3ff}
.wrap{max-width:1120px;margin:0 auto;padding:0 20px}
h1{margin:0 0 6px;font-size:26px}h2{font-size:18px;margin:28px 0 10px}
.sub{color:#c8d3e0;max-width:820px;margin:0}
.links{margin-top:14px;display:flex;gap:18px;flex-wrap:wrap;font-size:14px}
.note{background:#fff7e6;border:1px solid #f3d19c;border-radius:8px;padding:10px 14px;margin:18px 0 0;font-size:14px}
.flow{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:18px 0 0}
.step{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;font-size:13px;color:var(--muted)}
.step b{display:block;color:var(--fg);font-size:14px;margin-bottom:2px}
.cards{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin-top:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card .n{font-size:24px;font-weight:650}.card .l{color:var(--muted);font-size:13px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:9px 12px;border-bottom:1px solid var(--line);text-align:left;font-size:14px;vertical-align:top}
th{background:#eef2f6;font-weight:600;color:var(--muted);font-size:13px}tr:last-child td{border-bottom:0}
.badge{display:inline-block;padding:2px 9px;border-radius:99px;color:#fff;font-size:12px;font-weight:650;letter-spacing:.02em}
.urgent{background:var(--urgent)}.flagged{background:var(--flagged)}.routine{background:var(--routine)}
.muted{color:var(--muted)}.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px;word-break:break-all}
.imgs{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.imgs figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.imgs img{width:100%;display:block;background:#000}.imgs figcaption{background:var(--card);padding:8px 12px;font-size:13px;color:var(--muted)}
.cols{display:grid;grid-template-columns:3fr 2fr;gap:20px}
.bar{display:grid;grid-template-columns:150px 1fr 48px;align-items:center;gap:8px;font-size:13px;margin:3px 0}
.track{position:relative;height:12px;background:#e9edf2;border-radius:6px}
.fill{position:absolute;left:0;top:0;bottom:0;border-radius:6px;background:#9aa7b6}.fill.on{background:var(--urgent)}
.thr{position:absolute;top:-3px;bottom:-3px;width:2px;background:#0f1b2d}
footer{color:var(--muted);font-size:13px;padding:30px 0 40px}
@media (max-width:820px){.flow,.cards{grid-template-columns:1fr 1fr}.cols,.imgs{grid-template-columns:1fr}
table{display:block;overflow-x:auto}}
"""


def _e(v) -> str:
    return html.escape("" if v is None else str(v))


def _page(title: str, header: str, body: str) -> str:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{_e(title)}</title>"
            f"<style>{CSS}</style></head><body><header><div class=wrap>{header}</div></header>"
            f"<main class=wrap>{body}</main><footer class=wrap>Research and portfolio demo. Not a medical device; "
            f"AI scores are a triage aid, not a diagnosis. Images: NIH Clinical Center ChestX-ray dataset "
            f"(Wang et al., CVPR 2017).</footer></body></html>")


@dataclass(frozen=True)
class Links:
    """Where the pages point: the live API's routes, or the files of a static snapshot.

    A snapshot is a folder of plain files that any static host can serve. It has no DICOM
    viewer, API or health check behind it, so those links are left out.
    """
    viewer_base: str = ""          # Orthanc UI and viewer, as a browser reaches them
    repo_url: str = ""
    static: bool = False

    def home(self) -> str:
        return "index.html" if self.static else "/"

    def study(self, sop: str) -> str:
        return f"study-{quote(sop)}.html" if self.static else f"/view/{quote(sop)}"

    def picture(self, sop: str, kind: str) -> str:
        """kind: "image" (the original) or "heatmap"."""
        return f"img/{quote(sop)}-{kind}.jpg" if self.static else f"/studies/{quote(sop)}/{kind}.png"

    def result(self, sop: str) -> str:
        return f"json/study-{quote(sop)}.json" if self.static else f"/studies/{quote(sop)}"

    def trail(self, sop: str) -> str:
        return f"json/audit-{quote(sop)}.json" if self.static else f"/audit?sop_uid={quote(sop)}"

    def verify(self) -> str:
        return "json/audit-verify.json" if self.static else "/audit/verify"

    def viewer(self, study_uid: str) -> str | None:
        return None if self.static else f"{self.viewer_base}/stone-webviewer/index.html?study={quote(study_uid)}"

    def nav(self) -> str:
        if self.static:
            items = [("Worklist", self.home()), ("Audit chain check", self.verify()),
                     ("Full audit log", "json/audit.json"), ("Model evaluation", "json/eval.json")]
        else:
            items = [("Worklist", "/"), ("DICOM viewer (Orthanc)", f"{self.viewer_base}/ui/app/"),
                     ("API docs", "/docs"), ("Audit chain check", "/audit/verify"), ("Health", "/health")]
        if self.repo_url:
            items.append(("Source code", self.repo_url))
        return "<div class=links>" + "".join(f"<a href='{_e(u)}'>{_e(t)}</a>" for t, u in items) + "</div>"


def landing(jobs: list[dict], rejected: list[dict], failed: int, chain: dict, model: str | None,
            calibration: str, links: Links, read_only: bool = False, snapshot: str = "") -> str:
    urgent = sum(j["priority"] == "URGENT" for j in jobs)
    lat = [j["latency_ms"] for j in jobs if j.get("latency_ms")]
    mean_lat = f"{sum(lat) / len(lat):.0f} ms" if lat else "-"
    chain_txt = "intact" if chain["ok"] else f"BROKEN at #{chain['first_bad_id']}"

    header = (
        "<h1>Chest X-ray triage behind a DICOM server</h1>"
        "<p class=sub>The workflow a hospital runs around an imaging model: X-rays arrive at a PACS over DICOM, "
        "a model scores each one, the heat map and a structured report go back into the same study, "
        "and every step lands in a tamper-evident audit log. Urgent studies rise to the top of the worklist.</p>"
        + links.nav())

    flow = "".join(f"<div class=step><b>{t}</b>{d}</div>" for t, d in [
        ("1 · DICOM in", "A modality sends the image to Orthanc with C-STORE."),
        ("2 · Input gate", "Only frontal chest DX/CR is scored; everything else is rejected with a reason."),
        ("3 · Model", "DenseNet-121 (NIH ChestX-ray14), 14 findings, Grad-CAM heat map."),
        ("4 · Results to PACS", "Secondary Capture heat map + SR report, same study, new series."),
        ("5 · Audit", "Hash-chained, append-only log of every receive, score, store and view."),
    ])
    cards = "".join(f"<div class=card><div class=n>{n}</div><div class=l>{l}</div></div>" for n, l in [
        (len(jobs), "studies scored"), (urgent, "flagged URGENT"), (len(rejected), "rejected by input gate"),
        (mean_lat, "mean time to result"), (chain_txt, f"audit chain · {chain['records']} records"),
    ])

    rows = []
    for j in jobs:
        flagged = [f for f in (j.get("flagged") or "").split(",") if f]
        flagged_txt = ", ".join(f"{f} {j['findings'][f]:.2f}" for f in flagged) or "<span class=muted>none</span>"
        rows.append(
            f"<tr><td><span class='badge {PRIORITY_CLASS.get(j['priority'], '')}'>{_e(j['priority'])}</span></td>"
            f"<td><a href='{_e(links.study(j['sop_uid']))}'>{_e(j['accession'])}</a></td><td>{_e(j['patient_id'])}</td>"
            f"<td>{flagged_txt if not flagged else _e(flagged_txt)}</td>"
            f"<td>{_e(j['top_finding'])} <span class=muted>{j['top_score']:.2f}</span></td>"
            f"<td>{j['latency_ms']:.0f} ms</td></tr>")
    worklist = ("<table><tr><th>Priority</th><th>Accession</th><th>Patient</th><th>Flagged findings</th>"
                "<th>Top finding</th><th>Time</th></tr>" + "".join(rows) + "</table>") if rows else \
        "<p class=muted>No studies yet. Send some with <code>scripts/send_studies.py</code>.</p>"

    rej = ""
    if rejected:
        rej = ("<h2>Rejected by the input gate</h2><table><tr><th>Accession</th><th>Reason</th><th>Received</th></tr>"
               + "".join(f"<tr><td>{_e(r['accession'])}</td><td>{_e(r['reject_reason'])}</td>"
                         f"<td class=muted>{_e(r['received_at'][:19].replace('T', ' '))}</td></tr>" for r in rejected)
               + "</table>")

    model_line = (f"<p class=muted>Model <span class=mono>{_e(model)}</span> · thresholds: {_e(calibration)}"
                  f"{' · ' + str(failed) + ' failed' if failed else ''}</p>") if model else ""

    note = "Research and portfolio demo on public NIH data. Not a medical device."
    if links.static:
        note += (f" This is a static snapshot of a real run{' on ' + _e(snapshot) if snapshot else ''}: every study "
                 "below went through the whole pipeline. The DICOM viewer and the API come with the full stack "
                 "(<code>docker compose up</code>, see the source code).")
    elif read_only:
        note += " This instance is read-only: browse everything, change nothing."
    body = (f"<p class=note>{note}</p><div class=flow>{flow}</div><div class=cards>{cards}</div>"
            f"<h2>Worklist <span class=muted style='font-weight:400'>· urgent first</span></h2>{model_line}"
            f"{worklist}{rej}")
    return _page("CXR triage worklist", header, body)


def study_page(job: dict, thresholds: dict[str, float], reference: str | None, events: list[dict],
               links: Links) -> str:
    sop = job["sop_uid"]
    header = (f"<h1>Study {_e(job['accession'])} "
              f"<span class='badge {PRIORITY_CLASS.get(job['priority'], '')}' style='vertical-align:middle'>"
              f"{_e(job['priority'])}</span></h1>"
              f"<p class=sub>Patient {_e(job['patient_id'])} · scored in {job['latency_ms']:.0f} ms · "
              f"model <span class=mono style='color:#c8d3e0'>{_e(job['model_version'])}</span></p>"
              + links.nav())

    bars = []
    for name, score in sorted(job["findings"].items(), key=lambda kv: -kv[1]):
        thr = thresholds.get(name, 0.5)
        on = score >= thr
        bars.append(
            f"<div class=bar><span>{'<b>' if on else ''}{_e(name)}{'</b>' if on else ''}</span>"
            f"<span class=track><span class='fill{' on' if on else ''}' style='width:{score * 100:.1f}%'></span>"
            f"<span class=thr style='left:{thr * 100:.1f}%' title='threshold {thr:.2f}'></span></span>"
            f"<span>{score:.2f}</span></div>")

    trail = "".join(
        f"<tr><td class=muted>{_e(e['ts'][11:23])}</td><td><b>{_e(e['event'])}</b></td><td>{_e(e['actor'])}</td>"
        f"<td class=mono>{_e(e['hash'][:16])}…</td></tr>" for e in events[-12:])

    ref = (f"<p><b>Reference label</b> (NIH, mined from reports by NLP, so noisy): {_e(reference)}</p>"
           if reference else "")
    viewer = links.viewer(job["study_uid"])
    viewer_txt = (f"<p><a href='{_e(viewer)}'>Open the study in the DICOM viewer</a> to see the original, the AI heat "
                  f"map series and the SR report side by side.</p>" if viewer else
                  "<p class=muted>In the full stack the study also opens in a DICOM viewer, with the original, the AI "
                  "heat map series and the SR report side by side.</p>")
    body = (
        f"<h2>Original and model heat map</h2><div class=imgs>"
        f"<figure><img src='{_e(links.picture(sop, 'image'))}' alt='Original radiograph'>"
        f"<figcaption>Original DX image as received over DICOM</figcaption></figure>"
        f"<figure><img src='{_e(links.picture(sop, 'heatmap'))}' alt='Grad-CAM heat map'>"
        f"<figcaption>Grad-CAM for the top finding: the strongest region, with its peaks ringed. "
        f"Stored back in the PACS as a Secondary Capture</figcaption></figure>"
        f"</div>{viewer_txt}"
        f"<div class=cols><div><h2>Scores</h2>"
        f"<p class=muted>Bar = model score; black tick = calibrated threshold (95% specificity). "
        f"Red = over threshold, so flagged.</p>{''.join(bars)}{ref}</div>"
        f"<div><h2>Audit trail</h2><table><tr><th>Time (UTC)</th><th>Event</th><th>Actor</th><th>Hash</th></tr>"
        f"{trail}</table><p class=muted>Each record stores the hash of the one before it. "
        f"<a href='{_e(links.trail(sop))}'>Full trail as JSON</a> · "
        f"<a href='{_e(links.result(sop))}'>result as JSON</a></p>"
        f"</div></div>")
    return _page(f"Study {job['accession']}", header, body)
