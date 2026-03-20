from __future__ import annotations

from pathlib import Path
import glob
import json
import re
from typing import Any
from urllib.parse import urlparse


def load_btwb_workouts(root_dir: Path) -> dict:
    glob_pattern = str(root_dir / "year=????" / "month=??.json")
    files = glob.glob(glob_pattern)
    data = []
    for f in files:
        with open(f, "r", encoding="utf-8") as fp:
            data.append(json.load(fp))
    data = {k: v for d in data for k, v in d.items()}
    return data


def _iter_monthly_json_keys(*, prefix: str) -> re.Pattern[str]:
    """
    Match objects like:
    - year=2026/month=03.json
    - <prefix>/year=2026/month=03.json
    """
    p = prefix.strip("/").replace("\\", "/")
    if p:
        p = re.escape(p) + "/"
    return re.compile(rf"^{p}year=\d{{4}}/month=\d{{2}}\.json$")


def load_btwb_workouts_from_gcs(*, bucket: str, prefix: str = "") -> dict[str, Any]:
    """
    Load and merge all monthly JSON objects stored as:
    `gs://<bucket>/<prefix>/year=YYYY/month=MM.json`
    into a single dict keyed by YYYY-MM-DD.
    """
    from google.cloud import storage  # type: ignore

    client = storage.Client()
    b = client.bucket(bucket)

    normalized_prefix = prefix.strip("/").replace("\\", "/")
    list_prefix = f"{normalized_prefix}/year=" if normalized_prefix else "year="
    month_key_re = _iter_monthly_json_keys(prefix=normalized_prefix)

    merged: dict[str, Any] = {}
    for blob in client.list_blobs(b, prefix=list_prefix):
        name = getattr(blob, "name", "") or ""
        if not month_key_re.match(name):
            continue
        try:
            raw = blob.download_as_text(client=client)
            obj = json.loads(raw)
            if isinstance(obj, dict):
                merged.update(obj)
        except Exception:
            # Best-effort rebuild: skip unreadable/corrupt month files.
            continue
    return merged


def convert_to_calendar(data: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Convert BTWB workout dict into a list of FullCalendar-compatible events.

    Expected input shape (per day):
      { "YYYY-MM-DD": { "<workout_id>": "<description>", ... }, ... }
    """
    events: list[dict[str, Any]] = []
    for day, workouts in (data or {}).items():
        if not isinstance(day, str) or not day:
            continue
        if not isinstance(workouts, dict):
            continue
        # Skip error rows like {"error": {...}} written by the scraper.
        if "error" in workouts:
            continue
        for _, desc in workouts.items():
            if not isinstance(desc, str) or not desc.strip():
                continue
            events.append({"title": desc, "start": day, "allDay": True})
    return events


def _parse_gcs_uri(uri: str) -> tuple[str, str]:
    """
    Parse `gs://bucket/path/to/object` into (bucket, object_name).

    `object_name` may be empty if the URI is just `gs://bucket`.
    """
    s = (uri or "").strip()
    if not s.startswith("gs://"):
        raise ValueError(f"Not a GCS URI: {uri!r}")
    parsed = urlparse(s)
    bucket = (parsed.netloc or "").strip()
    key = (parsed.path or "").lstrip("/")
    if not bucket:
        raise ValueError(f"Invalid GCS URI (missing bucket): {uri!r}")
    return bucket, key


def rebuild_calendar_events_gcs(
    *,
    bucket: str,
    prefix: str = "",
    dst_relpath: str = "calendar-events.json",
    indent: int | None = 2,
    dst_gcs_uri: str | None = None,
    make_public: bool = False,
) -> list[dict[str, Any]]:
    """
    Rebuild and upload `calendar-events.json` to:
    `gs://<bucket>/<prefix>/<dst_relpath>`

    If `dst_gcs_uri` is provided (e.g. `gs://box.crossvalidatedfitness.com/data/calendar-events.json`),
    the output is written there instead of the source bucket/prefix.
    """
    from google.cloud import storage  # type: ignore

    data = load_btwb_workouts_from_gcs(bucket=bucket, prefix=prefix)
    events = convert_to_calendar(data)
    events.sort(key=lambda e: (e.get("start", ""), e.get("title", "")))

    text = json.dumps(events, indent=indent)

    client = storage.Client()

    if dst_gcs_uri:
        dst_bucket, key = _parse_gcs_uri(dst_gcs_uri)
        if not key or key.endswith("/"):
            key = f"{key.rstrip('/')}/calendar-events.json".lstrip("/")
        b = client.bucket(dst_bucket)
    else:
        b = client.bucket(bucket)
        normalized_prefix = prefix.strip("/").replace("\\", "/")
        key = dst_relpath.lstrip("/").replace("\\", "/")
        if normalized_prefix:
            key = f"{normalized_prefix}/{key}"

    blob = b.blob(key)
    blob.upload_from_string(text, content_type="application/json", client=client)
    if make_public:
        # This may fail under Uniform Bucket-Level Access / public access prevention.
        try:
            blob.make_public(client=client)
        except Exception:
            pass
    return events

