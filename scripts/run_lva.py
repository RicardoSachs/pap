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
#   # Every day in a range that has a raw CSV on disk (backfill, or
#   # after adding a ticker to config/pipelines.yaml)
#   python scripts/run_lva.py --start 2026-01-01 --end 2026-11-27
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
    args = parser.parse_args()
    if args.end and not args.start:
        parser.error("--end requires --start.")

    setup_logging("run_lva")

    from src.pipelines.prices.lva.run import run, run_history, run_range, run_scheduled

    if args.history is not None:
        run_history(None if args.history is True else args.history)
        return 0
    if args.start:
        run_range(args.start, args.end or date.today())
        return 0
    if args.scheduled:
        return 0 if run_scheduled() else 1
    return 0 if run(args.date) else 1


if __name__ == "__main__":
    raise SystemExit(main())
