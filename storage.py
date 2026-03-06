from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
from typing import Any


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

