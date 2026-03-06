from scrape import launch_driver, login_to_btwb, get_workouts_for_day
from helpers import exc_to_record
from datetime import date, datetime, timedelta
from tqdm import tqdm
import random, time

from storage import safe_load_json_dict, compute_refetch_dates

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

    month_cursor = date(start.year, start.month, 1)
    while month_cursor <= end:
        year = month_cursor.year
        month = month_cursor.month

        month_dates = list_days_for_month(year, month)
        dates_to_pull = [d for d in month_dates if (start <= d <= end)]

        if len(dates_to_pull) == 0:
            print(f"no dates to pull for {year}-{month:02d}, skipping")
        else:
            year_dir = outdir / f"year={year}"
            Path.mkdir(year_dir, parents=True, exist_ok=True)
            filename = year_dir / f"month={month:02d}.json"

            if filename.exists():
                print(f"{year}-{month:02d} exists, checking for errors to refetch")
                existing = safe_load_json_dict(filename)
                refetch_dates = compute_refetch_dates(
                    existing=existing,
                    dates_to_pull=dates_to_pull,
                    refetch_any_error_rows=True,
                )

                if not refetch_dates:
                    print(f"no errors/missing dates for {year}-{month:02d}, skipping")
                else:
                    print(f"refetching {len(refetch_dates)} days for {year}-{month:02d}")
                    refreshed = fetch_workouts_for_dates(refetch_dates)
                    merged = {**existing, **refreshed}

                    with open(filename, "w") as f:
                        json.dump(merged, f, indent=4)
            else:
                print(f"{year}-{month:02d} does not exist, creating")
                workouts_all_dates = fetch_workouts_for_dates(dates_to_pull)
                with open(filename, "w") as f:
                    json.dump(workouts_all_dates, f, indent=4)

        if month == 12:
            month_cursor = date(year + 1, 1, 1)
        else:
            month_cursor = date(year, month + 1, 1)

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

                rec = exc_to_record(last_exc, 
                    context=context
                    )
                workouts = {"error": rec}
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