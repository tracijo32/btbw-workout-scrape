from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin
import traceback

def url_path_join(base: str, *parts) -> str:
    """Join URL path parts like (but always with /)."""
    base = base if base.endswith('/') else base + '/'
    rel = '/'.join(str(p).strip('/') for p in parts if p is not None)
    return urljoin(base, rel)

def list_days_between(
    start_date: date | datetime, 
    end_date: date | datetime
):
    """List all days between two dates."""
    if isinstance(start_date, datetime):
        start_date = start_date.date()
    if isinstance(end_date, datetime):
        end_date = end_date.date()
    days = []
    current_date = start_date
    while current_date <= end_date:
        days.append(current_date)
        current_date += timedelta(days=1)
    return days

def list_days_for_month(year: int, month: int):
    """List all days in a calendarmonth for a given year and month."""
    days = []
    current_date = date(year, month, 1)
    while current_date.month == month and current_date.year == year:
        days.append(current_date)
        current_date += timedelta(days=1)
    return days

def list_days_for_year(year: int):
    """List all days in a year."""
    days = []
    for month in range(1, 13):
        days.extend(list_days_for_month(year, month))
    return days

def list_lookback_dates(
    n_days: int, 
    from_date: date | datetime | None = None
):
    if from_date is None:
        from_date = date.today()
    if isinstance(from_date, datetime):
        from_date = from_date.date()

    days = [
        from_date - timedelta(days=i)
        for i in range(n_days)
    ]
    return days

def exc_to_record(e: Exception, *, context: dict) -> dict:
    rec = {
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "context": context,  # date, attempt, function, etc.
        "exception": {
            "type": type(e).__name__,
            "message": str(e),
            "repr": repr(e),
        },
        "traceback": traceback.format_exc(),
    }
    return rec