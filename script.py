import argparse

import fetch


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run the fetch.py main workflow (BTWB workout scrape)."
    )
    p.add_argument("--year-start", type=int, default=2022)
    p.add_argument("--year-end", type=int, default=2026)
    p.add_argument(
        "--target-root-path",
        default=None,
        help="Output directory for monthly JSON files (default: ~/data/btwb/workouts).",
    )
    return p.parse_args()


def main() -> int:
    args = _parse_args()
    return fetch.main(
        year_start=args.year_start,
        year_end=args.year_end,
        target_root_path=args.target_root_path,
    )


if __name__ == "__main__":
    raise SystemExit(main())

