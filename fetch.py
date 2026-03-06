from scrape import launch_driver, login_to_btwb, get_workouts_for_day
from helpers import exc_to_record
from datetime import date, datetime, timedelta
from tqdm import tqdm
import random, time

from storage import safe_load_json_dict, compute_refetch_dates
from typing import Any
from dataclasses import dataclass

def _coerce_date(d, *, default: date) -> date:
    if d is None:
        return default
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    if isinstance(d, str):
        s = d.strip()
        for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                pass
        raise ValueError(f"Invalid date string {d!r}. Expected YYYY-MM-DD or MM/DD/YYYY.")
    raise TypeError(f"Invalid date value of type {type(d).__name__}: {d!r}")

@dataclass(frozen=True)
class _MonthPlan:
    year: int
    month: int
    filename: "Any"  # Path, but imported lazily in main
    existing: dict[str, Any]
    fetch_dates: list[date]

def _fetch_workouts_for_single_date(
    driver,
    d: date,
    *,
    error_page_source_chars: int = 2000,
    max_attempts_per_day: int = 3,
    restart_driver_on_persistent_failure: bool = True,
):
    """
    Fetch workouts for a single date using an already-launched driver.

    Returns (workouts_for_day, driver). The driver may be replaced if we decide
    to restart on persistent failures.
    """
    last_exc: Exception | None = None
    workouts = None

    for attempt in range(1, max_attempts_per_day + 1):
        try:
            workouts = get_workouts_for_day(driver, d)
            last_exc = None
            break
        except Exception as e:
            last_exc = e
            # Try a lightweight refresh before retrying the same day.
            try:
                driver.refresh()
            except Exception:
                pass

            sleep_s = min(30.0, 1.0 * (2 ** (attempt - 1)))
            sleep_s += random.uniform(0.0, 0.6)
            time.sleep(sleep_s)

    # If the day still failed, optionally restart the driver and try once more.
    if (workouts is None) and restart_driver_on_persistent_failure:
        try:
            if driver:
                driver.quit()
        except Exception:
            pass
        driver = _launch_driver_and_login_with_retries()
        try:
            workouts = get_workouts_for_day(driver, d)
            last_exc = None
        except Exception as e:
            last_exc = e

    if last_exc is not None:
        context = {
            "date": d.strftime("%Y-%m-%d"),
            "stage": "get_workouts_for_day",
            "url": getattr(driver, "current_url", None),
            "attempts": max_attempts_per_day,
        }
        # Extra context for debugging (kept small to avoid bloating JSON output).
        try:
            context["title"] = getattr(driver, "title", None)
        except Exception:
            pass
        try:
            if error_page_source_chars and error_page_source_chars > 0:
                context["page_source_snippet"] = (driver.page_source or "")[:error_page_source_chars]
        except Exception:
            pass

        rec = exc_to_record(last_exc, context=context)
        workouts = {"error": rec}

    return workouts, driver

def main(
    *,
    start_date=None,
    end_date=None,
    lookback_days: int | None = None,
    outdir=None,
) -> int:
    from pathlib import Path
    from helpers import list_days_for_month
    import json
    from collections import defaultdict

    from dotenv import load_dotenv
    load_dotenv()

    today = date.today()

    if lookback_days is not None:
        if lookback_days <= 0:
            raise ValueError("lookback_days must be > 0")
        start = today - timedelta(days=lookback_days - 1)
        end = today
    else:
        start = _coerce_date(start_date, default=date(2021, 10, 1))
        end = _coerce_date(end_date, default=today)
        # Don't attempt to fetch future dates.
        if end > today:
            end = today

    if start > end:
        raise ValueError(f"start_date {start} is after end_date {end}")

    if outdir is None:
        outdir = Path.home() / "data" / "btwb" / "workouts"
    else:
        outdir = Path(outdir)

    Path.mkdir(outdir, parents=True, exist_ok=True)

    # Phase 1: Plan which dates still need to be fetched by scanning existing monthly files.
    month_plans: list[_MonthPlan] = []
    month_cursor = date(start.year, start.month, 1)
    while month_cursor <= end:
        year = month_cursor.year
        month = month_cursor.month

        month_dates = [d for d in list_days_for_month(year, month) if (start <= d <= end)]
        if not month_dates:
            # Nothing in this month intersects the requested range.
            pass
        else:
            year_dir = outdir / f"year={year}"
            filename = year_dir / f"month={month:02d}.json"

            if filename.exists():
                existing = safe_load_json_dict(filename)
                existing_keys = set(existing.keys())
                missing_dates = [d for d in month_dates if d.strftime("%Y-%m-%d") not in existing_keys]
                if missing_dates:
                    print(f"{year}-{month:02d}: {len(missing_dates)} missing days to fetch")
                    month_plans.append(
                        _MonthPlan(
                            year=year,
                            month=month,
                            filename=filename,
                            existing=existing,
                            fetch_dates=sorted(missing_dates),
                        )
                    )
                else:
                    print(f"{year}-{month:02d}: complete (no missing days), skipping")
            else:
                print(f"{year}-{month:02d}: file missing; will fetch {len(month_dates)} days and create it")
                month_plans.append(
                    _MonthPlan(
                        year=year,
                        month=month,
                        filename=filename,
                        existing={},
                        fetch_dates=sorted(month_dates),
                    )
                )

        # Advance to next month.
        if month == 12:
            month_cursor = date(year + 1, 1, 1)
        else:
            month_cursor = date(year, month + 1, 1)

    plans_by_month = {(p.year, p.month): p for p in month_plans}
    last_fetch_date_by_month: dict[tuple[int, int], date] = {
        (p.year, p.month): max(p.fetch_dates) for p in month_plans if p.fetch_dates
    }

    all_dates_to_fetch: list[date] = sorted(
        d for p in month_plans for d in p.fetch_dates
    )

    if not all_dates_to_fetch:
        print("no missing/error dates to fetch in the requested range")
        return 0

    print(f"fetching {len(all_dates_to_fetch)} total days across {len(month_plans)} month files")

    # Phase 2: Fetch all missing days in a single loop (single login), but flush results
    # month-by-month as soon as we complete the last needed day for that month.
    refreshed_by_month: dict[tuple[int, int], dict[str, Any]] = defaultdict(dict)

    driver = None
    try:
        driver = _launch_driver_and_login_with_retries()
        for d in tqdm(
            all_dates_to_fetch,
            desc="fetching workouts (all months)",
            unit="day",
            leave=True,
        ):
            ym = (d.year, d.month)
            workouts, driver = _fetch_workouts_for_single_date(driver, d)
            refreshed_by_month[ym][d.strftime("%Y-%m-%d")] = workouts

            # Light rate-limit + jitter to reduce transient timeouts / throttling.
            time.sleep(random.uniform(0.2, 0.8))

            # If this was the last planned fetch date for the month, merge + write now.
            last_d = last_fetch_date_by_month.get(ym)
            if last_d is not None and d == last_d:
                plan = plans_by_month[ym]
                merged = {**plan.existing, **refreshed_by_month[ym]}
                Path.mkdir(Path(plan.filename).parent, parents=True, exist_ok=True)
                with open(plan.filename, "w") as f:
                    json.dump(merged, f, indent=4)
                print(f"saved {ym[0]}-{ym[1]:02d} ({len(refreshed_by_month[ym])} updated days)")
    finally:
        if driver:
            driver.quit()

    return 0

def _launch_driver_and_login_with_retries(
    *,
    max_attempts: int = 4,
    base_sleep_s: float = 10.0,
) :
    """
    Launch a driver and log in, retrying on transient selenium timeouts.

    If login fails, we quit the driver, sleep a bit, and try again. This prevents
    the whole run from aborting before the per-day try/except can capture errors.
    """
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        driver = None
        try:
            print("launching driver")
            driver = launch_driver()
            print("logging in")
            login_to_btwb(driver, timeout_s=30)
            return driver
        except Exception as e:
            last_exc = e
            try:
                if driver:
                    driver.quit()
            except Exception:
                pass

            sleep_s = min(120.0, base_sleep_s * (2 ** (attempt - 1)))
            sleep_s += random.uniform(0.0, 2.5)
            print(f"login failed ({type(e).__name__}: {e}); sleeping {sleep_s:.1f}s then retrying ({attempt}/{max_attempts})")
            time.sleep(sleep_s)

    raise RuntimeError(f"Failed to launch+login after {max_attempts} attempts") from last_exc

def fetch_workouts_for_dates(
    dates_to_pull: list[date],
    *,
    inter_day_sleep_s: tuple[float, float] = (0.2, 0.8),
    error_page_source_chars: int = 2000,
    max_attempts_per_day: int = 3,
    restart_driver_on_persistent_failure: bool = True,
):
    all_workouts = {}
    driver = None
    try:
        driver = _launch_driver_and_login_with_retries()
        for d in tqdm(
            dates_to_pull, 
            desc='fetching workous for dates', 
            unit='days', 
            leave=True
        ):
            workouts, driver = _fetch_workouts_for_single_date(
                driver,
                d,
                error_page_source_chars=error_page_source_chars,
                max_attempts_per_day=max_attempts_per_day,
                restart_driver_on_persistent_failure=restart_driver_on_persistent_failure,
            )
            all_workouts[d.strftime('%Y-%m-%d')] = workouts

            # Light rate-limit + jitter to reduce transient timeouts / throttling.
            lo, hi = inter_day_sleep_s
            if hi and hi > 0:
                time.sleep(random.uniform(max(0.0, lo), max(0.0, hi)))
    finally:
        if driver:
            driver.quit()  
    return all_workouts

if __name__ == '__main__':
    raise SystemExit(main())