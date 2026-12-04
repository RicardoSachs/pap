# scripts/run_lva.py
# ---------------------------------------------------------------
# CLI entry point for the LVA fixed income indices feed.
#
# Ingestion reads files already on disk (data/raw/lva), so it runs on
# any machine with the data share and Postgres. Only --scheduled opens
# a browser, and only when the day's file is missing; downloading by
# hand is scripts/acquire/acquire_lva.py and acquire_lva_range.py.
#
# Usage:
#   # Previous Lima business day
#   python scripts/run_lva.py
#
#   # One day (re-running restates it)
#   python scripts/run_lva.py --date 2026-11-27
#
#   # Every day in a range that has a raw CSV on disk (after adding a
#   # ticker to config/pipelines.yaml)
#   python scripts/run_lva.py --start 2026-01-01 --end 2026-11-27
#
#   # The same range, DOWNLOADING first the days that are not on disk
#   python scripts/run_lva.py --start 2026-01-01 --end 2026-11-27 --download
#
#   # One day, downloading it if it is not on disk
#   python scripts/run_lva.py --date 2026-11-27 --download
#
#   # Backfill: download and load from the day after the last date loaded
#   # up to the previous business day (or from --start, the first time)
#   python scripts/run_lva.py --backfill
#   python scripts/run_lva.py --backfill --start 2024-01-01
#
#   # What a range or a backfill would do, without opening the browser
#   python scripts/run_lva.py --backfill --start 2024-01-01 --dry-run
#
#   # History exports: data/raw/lva/historicos, or a file/folder
#   python scripts/run_lva.py --history
#   python scripts/run_lva.py --history "C:\path\to\LKPGBA0.xls"
#
#   # The scheduler job body, once, by hand: download if missing, load
#   python scripts/run_lva.py --scheduled
# ---------------------------------------------------------------

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.shared.logging import setup_logging


def main() -> int:
    parser = argparse.ArgumentParser(
        description="LVA fixed income indices feed.",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument("--date", type=date.fromisoformat, default=None,
                        help="Run date YYYY-MM-DD. Defaults to the previous Lima business day.")
    parser.add_argument("--start", type=date.fromisoformat, default=None,
                        help="Range start YYYY-MM-DD: load every day with a raw CSV on disk.")
    parser.add_argument("--end", type=date.fromisoformat, default=None,
                        help="Range end YYYY-MM-DD. Defaults to today.")
    parser.add_argument("--history", nargs="?", type=Path, const=True, default=None,
                        help="Load the history exports (default data/raw/lva/historicos).")
    parser.add_argument("--scheduled", action="store_true",
                        help="Run the acquire_lva job body once.")
    parser.add_argument("--download", action="store_true",
                        help="With --date or --start: download from the portal the days\n"
                             "that are not on disk before loading.")
    parser.add_argument("--backfill", action="store_true",
                        help="Download and load from the day after the last date loaded\n"
                             "(or from --start) up to --end or the previous business day.\n"
                             "The last date loaded is the latest over EVERY LVA series: if\n"
                             "one ticker's history export reaches later than the daily\n"
                             "files, the days before it are skipped for the others - give\n"
                             "--start to cover them.")
    parser.add_argument("--dry-run", action="store_true",
                        help="With --backfill or --start --download: report the plan only.")
    parser.add_argument("--timeout", type=int, default=10,
                        help="Seconds to wait for the portal on each step. Default: 10.")
    parser.add_argument("--pause", type=float, default=1.0,
                        help="Seconds between days when downloading a range. Default: 1.")
    args = parser.parse_args()
    if args.end and not (args.start or args.backfill):
        parser.error("--end requires --start or --backfill.")
    if args.backfill and (args.date or args.history is not None or args.scheduled):
        parser.error("--backfill goes alone, or with --start / --end.")
    if args.download and not (args.date or args.start):
        parser.error("--download needs --date or --start (or use --backfill).")
    if args.dry_run and not (args.backfill or (args.start and args.download)):
        parser.error("--dry-run goes with --backfill or with --start --download.")

    setup_logging("run_lva")

    from src.pipelines.prices.lva.run import (
        run, run_backfill, run_history, run_range, run_scheduled,
    )

    if args.history is not None:
        run_history(None if args.history is True else args.history)
        return 0
    if args.backfill or (args.start and args.download):
        try:
            run_backfill(args.start, args.end, dry_run=args.dry_run,
                         timeout_seconds=args.timeout, pause_seconds=args.pause)
        except (ValueError, RuntimeError) as exc:
            print(f"ERROR: {exc}")
            return 1
        return 0
    if args.start:
        run_range(args.start, args.end or date.today())
        return 0
    if args.scheduled:
        return 0 if run_scheduled() else 1
    if args.date and args.download:
        from src.configs.machine_config import assert_scraper
        from src.scrapers.lva import daily_path, download_day

        if not daily_path(args.date).exists():
            assert_scraper()
            if not download_day(args.date, timeout_seconds=args.timeout):
                print(f"ERROR: the portal gave no table for {args.date}.")
                return 1
    return 0 if run(args.date) else 1


if __name__ == "__main__":
    raise SystemExit(main())
