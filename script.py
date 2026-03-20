import argparse

import fetch
from storage import make_outdir, GCSOutDir
from btwb_calendar import rebuild_calendar_events_gcs


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run the fetch.py main workflow (BTWB workout scrape)."
    )
    p.add_argument(
        "--smoke-test",
        action="store_true",
        help="Exit after verifying secrets/output access (no selenium).",
    )
    p.add_argument(
        "--start-date",
        default=None,
        help="Start date inclusive. Formats: YYYY-MM-DD or MM/DD/YYYY (default: 10/01/2021).",
    )
    p.add_argument(
        "--end-date",
        default=None,
        help="End date inclusive. Formats: YYYY-MM-DD or MM/DD/YYYY (default: today).",
    )
    p.add_argument(
        "--lookback-days",
        type=int,
        default=None,
        help="If set, fetch only the last N days (including today). Overrides start/end dates.",
    )
    p.add_argument(
        "--upsert",
        action="store_true",
        help="Force refetch/upsert all days in the requested date range (ignores existing keys).",
    )
    p.add_argument(
        "--outdir",
        default=None,
        help="Output directory for monthly JSON files. Can be local or gs://bucket/prefix (default: ~/data/btwb/workouts).",
    )
    # Back-compat / muscle memory alias.
    p.add_argument(
        "--target-root-path",
        dest="outdir",
        default=None,
        help=argparse.SUPPRESS,
    )
    return p.parse_args()


def main() -> int:
    import os

    args = _parse_args()
    out = make_outdir(args.outdir)

    rc = 1
    try:
        rc = fetch.main(
            smoke_test=args.smoke_test,
            force_refetch=args.upsert,
            start_date=args.start_date,
            end_date=args.end_date,
            lookback_days=args.lookback_days,
            outdir=args.outdir,
        )
        return rc
    except Exception as e:
        # Keep the daily job from losing the calendar refresh on fetch failures.
        print(f"fetch failed ({type(e).__name__}: {e})")
        return 1
    finally:
        try:
            if isinstance(out, GCSOutDir) and not args.smoke_test:
                dst = os.environ.get("CALENDAR_DST_GCS") or "gs://box.crossvalidatedfitness.com/data/calendar-events.json"
                events = rebuild_calendar_events_gcs(
                    bucket=out.bucket,
                    prefix=out.prefix,
                    dst_gcs_uri=dst,
                    make_public=True,
                )
                print(f"rebuilt calendar-events.json ({len(events)} events)")
        except Exception as e:
            print(f"calendar rebuild failed ({type(e).__name__}: {e})")


if __name__ == "__main__":
    raise SystemExit(main())

