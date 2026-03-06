from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import json
from pathlib import Path
from typing import Any
from typing import Protocol


def parse_date_key(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def has_traceback(err: Any) -> bool:
    if not isinstance(err, dict):
        return False
    tb = err.get("traceback")
    if not isinstance(tb, str):
        return False
    tb = tb.strip()
    if not tb:
        return False
    # `traceback.format_exc()` can produce this if called outside an active exception.
    if tb == "NoneType: None":
        return False
    return True


def needs_refetch(row: Any) -> bool:
    """
    True if a stored day entry should be refetched due to legacy/partial error shapes.

    Examples:
    - `{"error": None}`
    - `{"error": {...}}` but traceback missing/empty
    - `{"error": <non-dict>}` legacy/corrupt
    """
    if not isinstance(row, dict):
        return False
    if "error" not in row:
        return False
    err = row.get("error")
    if err is None:
        return True
    if not isinstance(err, dict):
        return True
    return not has_traceback(err)


def is_any_error_row(row: Any) -> bool:
    return isinstance(row, dict) and ("error" in row)


def safe_load_json_dict(path: Path) -> dict[str, Any]:
    """
    Load a JSON object from disk. Returns {} on any read/parse/type failure.
    """
    try:
        with open(path, "r") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class OutDir(Protocol):
    def exists(self, relpath: str) -> bool: ...
    def read_text(self, relpath: str) -> str: ...
    def write_text(self, relpath: str, text: str, *, content_type: str | None = None) -> None: ...


@dataclass(frozen=True)
class LocalOutDir:
    base: Path

    def exists(self, relpath: str) -> bool:
        return (self.base / Path(relpath)).exists()

    def read_text(self, relpath: str) -> str:
        return (self.base / Path(relpath)).read_text()

    def write_text(self, relpath: str, text: str, *, content_type: str | None = None) -> None:
        path = self.base / Path(relpath)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@dataclass(frozen=True)
class GCSOutDir:
    bucket: str
    prefix: str  # may be empty; never starts/ends with '/'

    def _key(self, relpath: str) -> str:
        rel = relpath.lstrip("/").replace("\\", "/")
        if not self.prefix:
            return rel
        return f"{self.prefix}/{rel}"

    def _client(self):
        # Imported lazily so local usage doesn't require the dependency.
        from google.cloud import storage  # type: ignore
        return storage.Client()

    def exists(self, relpath: str) -> bool:
        client = self._client()
        blob = client.bucket(self.bucket).blob(self._key(relpath))
        return bool(blob.exists(client=client))

    def read_text(self, relpath: str) -> str:
        client = self._client()
        blob = client.bucket(self.bucket).blob(self._key(relpath))
        return blob.download_as_text(client=client)

    def write_text(self, relpath: str, text: str, *, content_type: str | None = None) -> None:
        client = self._client()
        blob = client.bucket(self.bucket).blob(self._key(relpath))
        blob.upload_from_string(text, content_type=content_type, client=client)


def _parse_gcs_outdir(outdir: str) -> GCSOutDir:
    s = outdir.strip()
    if not s.startswith("gs://"):
        raise ValueError(f"Not a GCS URI: {outdir!r}")
    rest = s[len("gs://") :]
    if not rest:
        raise ValueError("GCS URI must be like gs://<bucket>[/<prefix>]")
    if "/" in rest:
        bucket, prefix = rest.split("/", 1)
    else:
        bucket, prefix = rest, ""

    bucket = bucket.strip()
    if not bucket:
        raise ValueError(f"Invalid GCS URI (missing bucket): {outdir!r}")

    prefix = prefix.strip().strip("/")
    return GCSOutDir(bucket=bucket, prefix=prefix)


def make_outdir(outdir: str | Path | None) -> OutDir:
    """
    Create an output target that can be either local or GCS.

    - Local: any non-`gs://` path.
    - GCS: `gs://bucket[/optional/prefix]`
    """
    if outdir is None:
        base = Path.home() / "data" / "btwb" / "workouts"
        base.mkdir(parents=True, exist_ok=True)
        return LocalOutDir(base=base)

    if isinstance(outdir, Path):
        outdir = str(outdir)

    s = str(outdir).strip()
    if s.startswith("gs://"):
        return _parse_gcs_outdir(s)

    base = Path(s)
    base.mkdir(parents=True, exist_ok=True)
    return LocalOutDir(base=base)


def safe_load_json_dict_from_outdir(outdir: OutDir, relpath: str) -> dict[str, Any]:
    """
    Load a JSON object from an OutDir. Returns {} on any read/parse/type failure.
    """
    try:
        raw = outdir.read_text(relpath)
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_json_dict_to_outdir(
    outdir: OutDir,
    relpath: str,
    data: dict[str, Any],
    *,
    indent: int | None = 4,
) -> None:
    text = json.dumps(data, indent=indent)
    outdir.write_text(relpath, text, content_type="application/json")


def compute_refetch_dates(
    *,
    existing: dict[str, Any],
    dates_to_pull: list[date],
    refetch_any_error_rows: bool = True,
) -> list[date]:
    month_date_keys = [d.strftime("%Y-%m-%d") for d in dates_to_pull]

    error_date_keys = [
        k
        for k, v in existing.items()
        if (needs_refetch(v) or (refetch_any_error_rows and is_any_error_row(v)))
    ]
    missing_date_keys = [k for k in month_date_keys if k not in existing]

    refetch_date_keys = sorted(set(error_date_keys + missing_date_keys))
    return [parse_date_key(k) for k in refetch_date_keys]

