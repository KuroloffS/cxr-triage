"""Container health checks (no curl in the image): `python -m triage.healthcheck worker|api`."""
from __future__ import annotations

import sys
import time
import urllib.request

from .config import settings


def main(role: str) -> int:
    if role == "worker":
        try:
            age = time.time() - settings.heartbeat_file.stat().st_mtime
        except FileNotFoundError:
            return 1
        return 0 if age < settings.heartbeat_stale_seconds else 1
    if role == "api":
        try:
            urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=5)
            return 0
        except Exception:
            return 1
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
