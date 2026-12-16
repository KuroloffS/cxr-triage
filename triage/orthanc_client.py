"""Thin client over Orthanc's REST API (the hospital's DICOM server in this demo)."""
from __future__ import annotations

from typing import Any

import requests

from .config import Settings


class Orthanc:
    def __init__(self, s: Settings):
        self.base = s.orthanc_url.rstrip("/")
        self.http = requests.Session()
        self.http.auth = (s.orthanc_user, s.orthanc_password)

    def _get(self, path: str, **params: Any) -> requests.Response:
        r = self.http.get(f"{self.base}{path}", params=params, timeout=30)
        r.raise_for_status()
        return r

    def changes(self, since: int, limit: int = 100) -> dict[str, Any]:
        return self._get("/changes", since=since, limit=limit).json()

    def series_instances(self, series_id: str) -> list[str]:
        return self._get(f"/series/{series_id}").json()["Instances"]

    def instance_file(self, instance_id: str) -> bytes:
        return self._get(f"/instances/{instance_id}/file").content

    def instance_preview(self, instance_id: str) -> bytes:
        return self._get(f"/instances/{instance_id}/preview").content

    def instance_tags(self, instance_id: str) -> dict[str, Any]:
        return self._get(f"/instances/{instance_id}/simplified-tags").json()

    def upload(self, dicom_bytes: bytes) -> str:
        r = self.http.post(f"{self.base}/instances", data=dicom_bytes,
                           headers={"Content-Type": "application/dicom"}, timeout=60)
        r.raise_for_status()
        return r.json()["ID"]

    def system(self) -> dict[str, Any]:
        return self._get("/system").json()
