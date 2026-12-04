# scripts/delete_benchmark.py
# ---------------------------------------------------------------
# Maintenance script: completely removes one or more benchmarks
# (composite indices, dim_portfolio source 'model' / portfolio_type
# 'benchmark') - definition, materialized facts and level series.
#
# The removal itself is removal.delete_benchmark(), the same function
# the API calls; this file is the command line around it. One
# transaction per procode. What goes, in FK dependency order:
#   1. every row that references the portfolio, as the catalog lists
#      the tables: the tracking-error history measured against it, the
#      fund link, the materialized holdings and valuation, the
#      contribution computed from it                    (derived)
#   2. benchmark_constituent, dim_benchmark_version     (definition)
#   3. fact_prices + series_registry of the level series
#   4. dim_portfolio row
#   5. dim_entity_identifiers + dim_entity (the 'index' entity), only
#      if no other series hangs off it - ensure_benchmark() adopts an
#      existing index entity with the same procode, and that one stays.
#
# This BREAKS the append-only rule of the definition tables on purpose:
# it is for test / mistaken benchmarks. One that business has consumed
# should be retired instead (dim_portfolio.status = 'inactive').
#
# Refused: a benchmark whose level series is a constituent (price or FX
# leg) of another benchmark - remove that one first.
# The constituents' own series are NOT touched (see delete_series.py).
#
# USE WITH CARE - destructive and irreversible.
# Always run --dry-run first to verify scope: it runs the same deletes
# inside the transaction and rolls them back, so the counts it prints
# are the ones the real run will produce.
#
# Usage:
#   python scripts/delete_benchmark.py --procode CLOWN --dry-run
#   python scripts/delete_benchmark.py --procode CLOWN
#   python scripts/delete_benchmark.py --procode CLOWN TEST_6040
# ---------------------------------------------------------------

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.db.connection import get_connection
from src.pipelines.analytics.benchmark import definitions, removal
from src.shared.logging import setup_logging

logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Delete benchmarks (definition, facts, level series) from the database.",
    )
    parser.add_argument(
        "--procode", nargs="+", required=True,
        help="One or more benchmark procodes (dim_portfolio.procode, source 'model').",
    )
    parser.add_argument(
        "--dry-run", action="store_true", dest="dry_run",
        help="Show what would be deleted without making any changes.",
    )
    args = parser.parse_args()
    setup_logging("delete_benchmark")

    for procode in args.procode:
        _delete_benchmark(procode, args.dry_run)

    logger.info("Dry run complete. No changes made." if args.dry_run else "Deletion complete.")


def _delete_benchmark(procode: str, dry_run: bool) -> None:
    tag = "[DRY RUN] " if dry_run else ""

    with get_connection() as conn:
        bench = definitions.benchmark_by_procode(conn, procode)
        if bench is None or bench["portfolio_type"] != definitions.PORTFOLIO_TYPE:
            logger.warning(f"'{procode}' is not a benchmark portfolio. Skipping.")
            return

        logger.info(
            f"{tag}benchmark '{procode}' ({bench['display_name']}) "
            f"portfolio_id={bench['portfolio_id']} entity_id={bench['entity_id']} "
            f"level series={bench['series_id']}"
        )
        try:
            result = removal.delete_benchmark(conn, bench["portfolio_id"])
        except removal.BenchmarkInUse as exc:
            logger.warning(f"{exc} Skipping.")
            return

        for table, n in result["removed"].items():
            if dry_run:
                logger.info(f"  {table}: {n:,} rows would be deleted")
            else:
                logger.info(f"  Deleted {n:,} rows from {table}.")
        if dry_run:
            # The deletes ran, so the counts are exact; undone here. The
            # commit get_connection() makes on exit then has nothing in it.
            conn.rollback()


if __name__ == "__main__":
    main()
