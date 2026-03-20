from scrape import launch_driver, login_to_btwb, get_workouts_for_day
from helpers import exc_to_record
from datetime import date, datetime, timedelta
from tqdm import tqdm
import random, time

from storage import (
    compute_refetch_dates,
    make_outdir,
    safe_load_json_dict_from_outdir,
    write_json_dict_to_outdir,
)
from typing import Any
from dataclasses import dataclass

def _http_login_diagnose(*, timeout_s: float = 30.0) -> None:
    """
    Minimal HTTP-only login attempt for diagnosing Cloud Run behavior.

    Controlled by env var BTWB_HTTP_DIAG=1; prints only status/URLs (no secrets).
    """
    import os
    import re
    import html as _html
    import urllib.request
    import urllib.parse
    from http.cookiejar import CookieJar

    login = os.environ.get("BTWB_LOGIN") or ""
    password = os.environ.get("BTWB_PASSWORD") or ""
    if not login or not password:
        print("http diag: missing BTWB_LOGIN/BTWB_PASSWORD; skipping")
        return

    cj = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    signin_url = "https://www.btwb.com/signin"
    headers = {"User-Agent": "Mozilla/5.0"}

    req = urllib.request.Request(signin_url, headers=headers, method="GET")
    with opener.open(req, timeout=timeout_s) as resp:
        code = getattr(resp, "status", None) or resp.getcode()
        body = resp.read().decode("utf-8", "replace")
    print(f"http diag: GET /signin status={code} url={signin_url}")

    m = re.search(r'name=\"authenticity_token\" value=\"([^\"]+)\"', body)
    token = _html.unescape(m.group(1)) if m else None
    if not token:
        print("http diag: could not find authenticity_token in /signin HTML")
        return

    form_action = None
    try:
        fm = re.search(r"<form[^>]*action=\"([^\"]+)\"", body, flags=re.IGNORECASE)
        if fm:
            form_action = _html.unescape(fm.group(1))
    except Exception:
        form_action = None

    post_url = urllib.parse.urljoin(signin_url, form_action or signin_url)
    print(f"http diag: form_action={form_action!r} post_url={post_url!r}")

    data = urllib.parse.urlencode(
        {
            "authenticity_token": token,
            "login": login,
            "password": password,
            "remember_me": "1",
            "commit": "Sign In",
        }
    ).encode("utf-8")

    post_req = urllib.request.Request(
        post_url,
        data=data,
        headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with opener.open(post_req, timeout=timeout_s) as resp2:
            code2 = getattr(resp2, "status", None) or resp2.getcode()
            final_url = resp2.geturl()
            body2 = resp2.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        code2 = getattr(e, "code", None)
        final_url = getattr(e, "url", None)
        try:
            body2 = e.read().decode("utf-8", "replace")
        except Exception:
            body2 = ""
        print(f"http diag: POST failed HTTPError code={code2} url={final_url}")
    except Exception as e:
        print(f"http diag: POST failed {type(e).__name__}: {e}")
        return

    stayed_on_signin = "/signin" in (final_url or "")
    print(
        "http diag: POST result "
        f"status={code2} final_url={final_url} stayed_on_signin={stayed_on_signin} "
        f"body_has_signin={'Sign In' in body2}"
    )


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
    relpath: str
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
    smoke_test: bool = False,
    force_refetch: bool = False,
    start_date=None,
    end_date=None,
    lookback_days: int | None = None,
    outdir=None,
) -> int:
    from helpers import list_days_for_month
    from collections import defaultdict

    from dotenv import load_dotenv
    load_dotenv()

    import os
    if os.environ.get("BTWB_HTTP_DIAG") == "1":
        _http_login_diagnose(timeout_s=30.0)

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

    out = make_outdir(outdir)

    if smoke_test:
        import os
        login = os.environ.get("BTWB_LOGIN") or ""
        password = os.environ.get("BTWB_PASSWORD") or ""
        if not login or not password:
            raise ValueError("Missing BTWB_LOGIN/BTWB_PASSWORD (expected from env/secrets).")

        write_json_dict_to_outdir(
            out,
            "_meta/smoke_test.json",
            {"ok": True, "ts_utc": datetime.utcnow().isoformat() + "Z"},
            indent=2,
        )
        print("smoke test ok (wrote _meta/smoke_test.json)")
        return 0

    # Phase 1: Plan which dates still need to be fetched by scanning existing monthly files.
    month_plans: list[_MonthPlan] = []
    # When running a lookback, we want to *upsert* recent days (late-entered workouts),
    # not just fill missing keys.
    force_refetch_in_range = force_refetch or (lookback_days is not None)
    month_cursor = date(start.year, start.month, 1)
    while month_cursor <= end:
        year = month_cursor.year
        month = month_cursor.month

        month_dates = [d for d in list_days_for_month(year, month) if (start <= d <= end)]
        if not month_dates:
            # Nothing in this month intersects the requested range.
            pass
        else:
            relpath = f"year={year}/month={month:02d}.json"

            if out.exists(relpath):
                existing = safe_load_json_dict_from_outdir(out, relpath)
                if force_refetch_in_range:
                    fetch_dates = sorted(month_dates)
                    print(f"{year}-{month:02d}: upserting {len(fetch_dates)} days (lookback)")
                    month_plans.append(
                        _MonthPlan(
                            year=year,
                            month=month,
                            relpath=relpath,
                            existing=existing,
                            fetch_dates=fetch_dates,
                        )
                    )
                else:
                    fetch_dates = compute_refetch_dates(existing=existing, dates_to_pull=month_dates)
                    if fetch_dates:
                        print(f"{year}-{month:02d}: {len(fetch_dates)} days to fetch (missing/error)")
                        month_plans.append(
                            _MonthPlan(
                                year=year,
                                month=month,
                                relpath=relpath,
                                existing=existing,
                                fetch_dates=fetch_dates,
                            )
                        )
                    else:
                        print(f"{year}-{month:02d}: complete (no missing/error days), skipping")
            else:
                print(f"{year}-{month:02d}: file missing; will fetch {len(month_dates)} days and create it")
                month_plans.append(
                    _MonthPlan(
                        year=year,
                        month=month,
                        relpath=relpath,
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
        print("no dates to fetch in the requested range")
        # Still rebuild the calendar index so downstream consumers can rely on it.
        _maybe_rebuild_calendar_events(out)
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
                write_json_dict_to_outdir(out, plan.relpath, merged, indent=4)
                print(f"saved {ym[0]}-{ym[1]:02d} ({len(refreshed_by_month[ym])} updated days)")
    finally:
        if driver:
            driver.quit()

    _maybe_rebuild_calendar_events(out)
    return 0


def _maybe_rebuild_calendar_events(out) -> None:
    """
    Best-effort: rebuild `calendar-events.json` for HTML calendars.

    - If `out` is a GCS output target, we read `year=*/month=??.json` from that
      bucket/prefix and write `calendar-events.json` back to the same location.
    - If `out` is local, we do nothing (the user request is specifically for GCS).
    """
    try:
        from storage import GCSOutDir  # type: ignore
        if not isinstance(out, GCSOutDir):
            return

        from btwb_calendar import rebuild_calendar_events_gcs

        events = rebuild_calendar_events_gcs(bucket=out.bucket, prefix=out.prefix)
        print(f"rebuilt calendar-events.json ({len(events)} events)")
    except Exception as e:
        # Don't fail the scrape if the calendar rebuild fails.
        print(f"calendar rebuild failed ({type(e).__name__}: {e})")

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
            # Cloud/container runs can be slower to render the login flow.
            login_to_btwb(driver, timeout_s=90)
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