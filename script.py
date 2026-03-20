import argparse

import fetch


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
    args = _parse_args()
    return fetch.main(
        smoke_test=args.smoke_test,
        force_refetch=args.upsert,
        start_date=args.start_date,
        end_date=args.end_date,
        lookback_days=args.lookback_days,
        outdir=args.outdir,
    )


if __name__ == "__main__":
    raise SystemExit(main())

