# src/pipelines/analytics/benchmark/removal.py
# ---------------------------------------------------------------------------
# Removing a benchmark whole. The definitions writer is append-only by
# contract (a version is never updated or deleted: test_definitions guards
# it), so the one operation that does delete lives here, apart, and takes
# the whole benchmark with it - never a version on its own.
#
# Same rules as the maintenance script scripts/delete_benchmark.py, which
# does this from the command line: a benchmark that another one holds as a
# constituent is refused, and an index entity that carries other series
# (ensure_benchmark adopts an existing one with the same procode) stays.
# ---------------------------------------------------------------------------

from __future__ import annotations

import logging

from .definitions import PORTFOLIO_TYPE, benchmark

logger = logging.getLogger(__name__)


class BenchmarkInUse(ValueError):
    """The benchmark's level series is a constituent (price or FX leg) of
    another benchmark: removing it would break that one's definition."""


def delete_benchmark(conn, portfolio_id: int) -> dict:
    """
    Removes a benchmark and everything that stands on it: the fund link,
    the materialized holdings and valuation, the versions with their
    constituents, the level series with its prices, the portfolio and the
    index entity with its identifiers. The entity stays when other series
    hang off it. Raises LookupError for an unknown benchmark and
    BenchmarkInUse when another benchmark holds this one's level series;
    version that one out of it first. Returns the rows removed per table.
    The caller commits.
    """
    bench = benchmark(conn, portfolio_id)
    if bench is None or bench["portfolio_type"] != PORTFOLIO_TYPE:
        raise LookupError(f"No benchmark with portfolio_id {portfolio_id}.")
    pid, eid, sid = bench["portfolio_id"], bench["entity_id"], bench["series_id"]
    cur = conn.cursor()

    if sid is not None:
        cur.execute(
            """
            SELECT DISTINCT p.display_name, p.procode
            FROM benchmark_constituent c
            JOIN dim_benchmark_version v ON v.version_id = c.version_id
            JOIN dim_portfolio p ON p.portfolio_id = v.portfolio_id
            WHERE (c.series_id = %s OR c.fx_series_id = %s
                   OR c.fx_divisor_series_id = %s)
              AND v.portfolio_id <> %s
            ORDER BY p.procode
            """,
            (sid, sid, sid, pid))
        holders = cur.fetchall()
        if holders:
            names = ", ".join(h["display_name"] or h["procode"] for h in holders)
            raise BenchmarkInUse(
                f"{bench['display_name'] or bench['procode']} is a constituent of "
                f"{names}. Declare a version of that benchmark without it first.")

    steps = [
        ("benchmark_assignment", "DELETE FROM benchmark_assignment WHERE portfolio_id = %s", pid),
        ("fact_positions_model", "DELETE FROM fact_positions_model WHERE portfolio_id = %s", pid),
        ("fact_portfolio_valuation", "DELETE FROM fact_portfolio_valuation WHERE portfolio_id = %s", pid),
        ("benchmark_constituent",
         "DELETE FROM benchmark_constituent WHERE version_id IN "
         "(SELECT version_id FROM dim_benchmark_version WHERE portfolio_id = %s)", pid),
        ("dim_benchmark_version", "DELETE FROM dim_benchmark_version WHERE portfolio_id = %s", pid),
        ("fact_prices", "DELETE FROM fact_prices WHERE series_id = %s", sid),
        ("series_registry", "DELETE FROM series_registry WHERE series_id = %s", sid),
        ("dim_portfolio", "DELETE FROM dim_portfolio WHERE portfolio_id = %s", pid),
    ]
    removed: dict[str, int] = {}
    for table, sql, key in steps:
        if key is None:
            removed[table] = 0
            continue
        cur.execute(sql, (key,))
        removed[table] = cur.rowcount

    # The index entity is the benchmark's own unless ensure_benchmark
    # adopted an existing one: with other series on it, it stays.
    removed["dim_entity"] = 0
    if eid is not None:
        cur.execute("SELECT COUNT(*) AS n FROM series_registry WHERE entity_id = %s", (eid,))
        if cur.fetchone()["n"] == 0:
            cur.execute("DELETE FROM dim_entity_identifiers WHERE entity_id = %s", (eid,))
            cur.execute("DELETE FROM dim_entity WHERE entity_id = %s AND entity_type = 'index'", (eid,))
            removed["dim_entity"] = cur.rowcount
    logger.info(f"benchmark {bench['procode']} (portfolio_id={pid}) removed: {removed}")
    return {"procode": bench["procode"], "display_name": bench["display_name"], "removed": removed}
