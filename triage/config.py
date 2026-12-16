"""All settings come from environment variables so the same code runs locally and in compose."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _list(name: str, default: str) -> list[str]:
    return [s.strip() for s in os.getenv(name, default).split(",") if s.strip()]


@dataclass(frozen=True)
class Settings:
    orthanc_url: str = os.getenv("ORTHANC_URL", "http://localhost:8042")
    orthanc_user: str = os.getenv("ORTHANC_USER", "triage")
    orthanc_password: str = os.getenv("ORTHANC_PASSWORD", "triage")

    db_path: Path = Path(os.getenv("TRIAGE_DB", "var/triage.db"))
    # The worker touches this file every loop; health checks treat an old file as a hung worker.
    heartbeat_stale_seconds: float = float(os.getenv("HEARTBEAT_STALE_SECONDS", "120"))
    poll_seconds: float = float(os.getenv("POLL_SECONDS", "2"))
    max_attempts: int = int(os.getenv("MAX_ATTEMPTS", "3"))
    retry_after_seconds: float = float(os.getenv("RETRY_AFTER_SECONDS", "30"))

    model_weights: str = os.getenv("MODEL_WEIGHTS", "densenet121-res224-nih")
    device: str = os.getenv("DEVICE", "cpu")

    # Findings that push a study to the top of the worklist when flagged.
    urgent_findings: list[str] = field(
        default_factory=lambda: _list("URGENT_FINDINGS", "Pneumothorax,Effusion,Consolidation,Pneumonia,Edema,Mass")
    )
    # Fallback threshold: the checkpoint's own operating point maps to 0.5 (see model.py).
    flag_threshold: float = float(os.getenv("FLAG_THRESHOLD", "0.5"))
    # Per-finding thresholds from scripts/evaluate.py (site calibration). Used only when
    # the file was produced for the exact model version that is loaded.
    thresholds_file: Path = Path(os.getenv("THRESHOLDS_FILE", str(Path(__file__).with_name("thresholds.json"))))

    accepted_modalities: list[str] = field(default_factory=lambda: _list("ACCEPTED_MODALITIES", "CR,DX"))
    accepted_views: list[str] = field(default_factory=lambda: _list("ACCEPTED_VIEWS", "PA,AP"))

    # Identifies DICOM objects this service wrote, so it never re-processes its own output.
    manufacturer: str = "XRAY-TRIAGE"
    institution_name: str = os.getenv("INSTITUTION_NAME", "Demo Hospital")

    # Web pages: where the Orthanc UI/viewer is reachable from a browser, the repo link,
    # and whether this is the public read-only demo (changes the wording only;
    # read-only is enforced by the proxy, see deploy/Caddyfile.public).
    viewer_base: str = os.getenv("VIEWER_BASE", "http://localhost:8042").rstrip("/")
    repo_url: str = os.getenv("REPO_URL", "")
    access: str = os.getenv("ACCESS", "private")


    @property
    def heartbeat_file(self) -> Path:
        return self.db_path.parent / "worker.heartbeat"


settings = Settings()
