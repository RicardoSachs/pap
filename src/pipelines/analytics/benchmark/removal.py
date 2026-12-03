# src/pipelines/analytics/benchmark/removal.py
# ---------------------------------------------------------------------------
# Removing a benchmark whole, or one of its versions. The definitions
# writer is append-only by contract (it never updates or deletes a version:
# test_definitions guards it), so the operations that do delete live here,
# apart, and are asked for by name.
#
# delete_benchmark: same rules as the maintenance script
# scripts/delete_benchmark.py, which does this from the command line: a
# benchmark that another one holds as a constituent is refused, and an
# index entity that carries other series (ensure_benchmark adopts an
# existing one with the same procode) stays.
#
# delete_version: takes one version out of the history, as if it had never
# been declared - the way to undo a version saved by mistake, which a
# correction on top cannot do when its date is wrong. The levels and the
# valuation carry no version in their key, so they go too and the caller
# rebuilds them from the versions that remain, in the same transaction.
# ---------------------------------------------------------------------------

from __future__ import annotations

import logging

from .definitions import PORTFOLIO_TYPE, benchmark, versions

logger = logging.getLogger(__name__)


class BenchmarkInUse(ValueError):
    """The benchmark's level series is a constituent (price or FX leg) of
    another benchmark: removing it would break that one's definition."""


class LastVersion(ValueError):
    """The version is the only one the benchmark has: without it there is
    nothing to build the index from."""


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
        # The ex-ante tracking error of a fund against this benchmark (the
        # Risk page): computed from it, and meaningless without it.
        ("fact_tracking_error",
         "DELETE FROM fact_tracking_error WHERE benchmark_portfolio_id = %s", pid),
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


def removable_version(conn, portfolio_id: int, version_id: int) -> dict:
    """
    The version, when it can be removed. Raises LookupError for an unknown
    benchmark or a version that is not one of its own, and LastVersion when
    it is the only one. Reads only.
    """
    bench = benchmark(conn, portfolio_id)
    if bench is None or bench["portfolio_type"] != PORTFOLIO_TYPE:
        raise LookupError(f"No benchmark with portfolio_id {portfolio_id}.")
    name = bench["display_name"] or bench["procode"]
    existing = versions(conn, portfolio_id)
    found = next((v for v in existing if v["version_id"] == version_id), None)
    if found is None:
        raise LookupError(f"Version {version_id} is not a version of {name}.")
    if len(existing) == 1:
        raise LastVersion(
            f"Version {version_id} is the only version of {name}: "
            "remove the benchmark instead.")
    return found


def delete_version(conn, portfolio_id: int, version_id: int) -> dict:
    """
    Removes one version of a benchmark: its basket, the holdings
    materialized under it, and the mention of it in the versions that
    superseded it. The stored levels and valuation go as well - they were
    built with this version in the chain and have no version in their key -
    so the caller MUST rebuild (materialize) before committing; the
    versions that remain then govern, by the usual rule.

    Raises as removable_version() does. Returns the rows removed per table.
    The caller commits.
    """
    removable_version(conn, portfolio_id, version_id)
    bench = benchmark(conn, portfolio_id)
    cur = conn.cursor()
    cur.execute(
        "UPDATE dim_benchmark_version SET supersedes_version_id = NULL "
        "WHERE supersedes_version_id = %s", (version_id,))
    steps = [
        ("fact_positions_model", "DELETE FROM fact_positions_model WHERE version_id = %s", version_id),
        ("benchmark_constituent", "DELETE FROM benchmark_constituent WHERE version_id = %s", version_id),
        ("dim_benchmark_version", "DELETE FROM dim_benchmark_version WHERE version_id = %s", version_id),
        ("fact_portfolio_valuation",
         "DELETE FROM fact_portfolio_valuation WHERE portfolio_id = %s", portfolio_id),
        ("fact_prices", "DELETE FROM fact_prices WHERE series_id = %s", bench["series_id"]),
    ]
    removed: dict[str, int] = {}
    for table, sql, key in steps:
        if key is None:
            removed[table] = 0
            continue
        cur.execute(sql, (key,))
        removed[table] = cur.rowcount
    logger.info(
        f"benchmark {bench['procode']} (portfolio_id={portfolio_id}): version {version_id} "
        f"removed: {removed}")
    return {"procode": bench["procode"], "display_name": bench["display_name"],
            "version_id": version_id, "removed": removed}
