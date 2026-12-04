# tests/analytics/benchmark/test_delete.py
# ---------------------------------------------------------------
# Removing a benchmark (removal.delete_benchmark): the fund link,
# the versions with their constituents, the level series with its
# prices, the portfolio and the index entity all go, and nothing else
# does. Needs a scratch PostgreSQL database (PAP_TEST_DBNAME) and is
# SKIPPED without one - same contract as test_assignment.py.
# ---------------------------------------------------------------

import datetime as dt
import os

import psycopg
import pytest
from psycopg.rows import dict_row

from src.db.bootstrap import create_schema
from src.db.queries import get_or_create_entity_id
from src.pipelines.analytics.benchmark import definitions, removal
from src.pipelines.analytics.benchmark.materialize import SOURCE_MODEL

DBNAME = os.environ.get("PAP_TEST_DBNAME")
pytestmark = pytest.mark.skipif(
    not DBNAME, reason="set PAP_TEST_DBNAME to a scratch database to run the DB tests")


@pytest.fixture
def conn():
    from src.shared.config_pg import get_db_config
    cfg = {**get_db_config(), "dbname": DBNAME}
    connection = psycopg.connect(
        host=cfg["host"], port=cfg["port"], dbname=cfg["dbname"],
        user=cfg["user"], password=cfg["password"], row_factory=dict_row)
    try:
        create_schema(connection)
        yield connection
    finally:
        connection.rollback()
        connection.close()


def _count(conn, sql, *params):
    cur = conn.cursor()
    cur.execute(sql, params)
    return cur.fetchone()["n"]


def test_delete_removes_the_benchmark_and_everything_on_it(conn):
    gone = definitions.ensure_benchmark(conn, "TEST_GONE", "Goes away")
    stays = definitions.ensure_benchmark(conn, "TEST_STAYS", "Stays")
    fund = get_or_create_entity_id(conn, "SPP_TEST_F2", "fund", name="Test Fondo 2")
    definitions.assign(conn, gone["portfolio_id"], fund)
    definitions.assign(conn, stays["portfolio_id"], fund)
    # A version with one constituent (the other benchmark's own series
    # serves as a constituent), and two levels of the series.
    definitions.add_version(
        conn, gone["portfolio_id"], effective_from=dt.date(2026, 1, 2),
        method="buy_and_hold", change_type="initial", reason="test",
        constituents=[{"label": "x", "series_id": stays["series_id"], "weight": 100}])
    cur = conn.cursor()
    for day, level in ((dt.date(2026, 1, 2), 100.0), (dt.date(2026, 1, 5), 101.0)):
        cur.execute("INSERT INTO fact_prices (series_id, date, price, source) VALUES (%s, %s, %s, %s)",
                    (gone["series_id"], day, level, SOURCE_MODEL))

    result = removal.delete_benchmark(conn, gone["portfolio_id"])

    assert result["procode"] == "TEST_GONE"
    assert result["removed"]["dim_portfolio"] == 1
    assert result["removed"]["dim_benchmark_version"] == 1
    assert result["removed"]["benchmark_constituent"] == 1
    assert result["removed"]["fact_prices"] == 2
    assert result["removed"]["benchmark_assignment"] == 1
    assert definitions.benchmark_by_procode(conn, "TEST_GONE") is None
    assert _count(conn, "SELECT COUNT(*) AS n FROM series_registry WHERE series_id = %s",
                  gone["series_id"]) == 0
    assert _count(conn, "SELECT COUNT(*) AS n FROM dim_entity WHERE entity_id = %s",
                  gone["entity_id"]) == 0
    # The other benchmark, its link and the fund entity are untouched.
    other = definitions.benchmark_by_procode(conn, "TEST_STAYS")
    assert other is not None and other["assigned_entity_id"] == fund
    assert _count(conn, "SELECT COUNT(*) AS n FROM dim_entity WHERE entity_id = %s", fund) == 1


def test_delete_refuses_a_benchmark_another_one_holds(conn):
    held = definitions.ensure_benchmark(conn, "TEST_HELD", "Held")
    holder = definitions.ensure_benchmark(conn, "TEST_HOLDER", "Holder")
    definitions.add_version(
        conn, holder["portfolio_id"], effective_from=dt.date(2026, 1, 2),
        method="buy_and_hold", change_type="initial", reason="test",
        constituents=[{"label": "x", "series_id": held["series_id"], "weight": 100}])

    with pytest.raises(removal.BenchmarkInUse, match="Holder"):
        removal.delete_benchmark(conn, held["portfolio_id"])
    assert definitions.benchmark_by_procode(conn, "TEST_HELD") is not None

    # The holder goes first, then the held one can.
    removal.delete_benchmark(conn, holder["portfolio_id"])
    removal.delete_benchmark(conn, held["portfolio_id"])
    assert definitions.benchmark_by_procode(conn, "TEST_HELD") is None


def test_delete_refuses_an_unknown_benchmark(conn):
    with pytest.raises(LookupError):
        removal.delete_benchmark(conn, 999_999)


# ---- What other pipelines hang on the benchmark's portfolio ---------------------

def test_delete_takes_the_tracking_error_measured_against_it(conn):
    bench = definitions.ensure_benchmark(conn, "TEST_TE", "Measured against")
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO dim_portfolio (procode, source, display_name, portfolio_type, base_currency, status) "
        "VALUES ('TEST_TE_FUND', 'fms', 'A fund', 'own_account', 'PEN', 'active') RETURNING portfolio_id")
    fund_portfolio = cur.fetchone()["portfolio_id"]
    for day in (dt.date(2026, 1, 5), dt.date(2026, 1, 6)):
        cur.execute(
            "INSERT INTO fact_tracking_error (portfolio_id, benchmark_portfolio_id, date, "
            "window_days, te, te_zero_vol) VALUES (%s, %s, %s, 250, 0.01, 0.01)",
            (fund_portfolio, bench["portfolio_id"], day))

    result = removal.delete_benchmark(conn, bench["portfolio_id"])

    assert result["removed"]["fact_tracking_error"] == 2
    assert _count(conn, "SELECT COUNT(*) AS n FROM fact_tracking_error "
                        "WHERE %s IN (portfolio_id, benchmark_portfolio_id)", bench["portfolio_id"]) == 0
    assert definitions.benchmark_by_procode(conn, "TEST_TE") is None
    # The fund's portfolio is not the benchmark's to remove.
    assert _count(conn, "SELECT COUNT(*) AS n FROM dim_portfolio WHERE portfolio_id = %s",
                  fund_portfolio) == 1


def test_a_benchmark_never_measured_reports_zero_tracking_error_rows(conn):
    bench = definitions.ensure_benchmark(conn, "TEST_NO_TE", "Never measured")
    result = removal.delete_benchmark(conn, bench["portfolio_id"])
    assert result["removed"]["fact_tracking_error"] == 0


def test_delete_takes_the_row_the_contribution_run_writes_for_it(conn):
    """The contribution run writes a 'residual' row per day for every
    portfolio with a valuation, benchmarks included."""
    bench = definitions.ensure_benchmark(conn, "TEST_CONTRIBUTION", "Passed over")
    conn.cursor().execute(
        "INSERT INTO fact_contribution (portfolio_id, date, source, method, position_type, "
        "position_key, contribution) VALUES (%s, %s, %s, 'market', 'residual', 'residual', 0.001)",
        (bench["portfolio_id"], dt.date(2026, 1, 5), SOURCE_MODEL))

    result = removal.delete_benchmark(conn, bench["portfolio_id"])

    assert result["removed"]["fact_contribution"] == 1
    assert definitions.benchmark_by_procode(conn, "TEST_CONTRIBUTION") is None


def test_delete_asks_the_catalog_which_tables_hold_the_portfolio(conn):
    """A table that references dim_portfolio and the removal has never
    heard of does not block it."""
    bench = definitions.ensure_benchmark(conn, "TEST_UNHEARD", "Referenced from elsewhere")
    cur = conn.cursor()
    cur.execute("CREATE TABLE test_unheard_of (portfolio_id INTEGER NOT NULL "
                "REFERENCES dim_portfolio (portfolio_id), note TEXT)")
    cur.execute("INSERT INTO test_unheard_of (portfolio_id, note) VALUES (%s, 'x')",
                (bench["portfolio_id"],))
    listed = removal.referencing_portfolio(conn)
    assert ("test_unheard_of", "portfolio_id") in listed
    assert ("fact_tracking_error", "benchmark_portfolio_id") in listed
    assert ("fact_tracking_error", "portfolio_id") in listed
    assert all(table != "dim_benchmark_version" for table, _ in listed)

    result = removal.delete_benchmark(conn, bench["portfolio_id"])

    assert result["removed"]["test_unheard_of"] == 1
    assert definitions.benchmark_by_procode(conn, "TEST_UNHEARD") is None


# ---- The refusal, and the entity that is not the benchmark's own ---------------

def test_the_refusal_says_to_remove_the_holder_even_after_a_newer_version(conn):
    held = definitions.ensure_benchmark(conn, "TEST_HELD2", "Held")
    holder = definitions.ensure_benchmark(conn, "TEST_HOLDER2", "Holder")
    other = definitions.ensure_benchmark(conn, "TEST_OTHER2", "Other")
    definitions.add_version(
        conn, holder["portfolio_id"], effective_from=dt.date(2026, 1, 2),
        method="buy_and_hold", change_type="initial", reason="test",
        constituents=[{"label": "x", "series_id": held["series_id"], "weight": 100}])
    # A newer version without it does not release it: the first one stays.
    definitions.add_version(
        conn, holder["portfolio_id"], effective_from=dt.date(2026, 2, 2),
        method="buy_and_hold", change_type="rebalance", reason="test",
        constituents=[{"label": "y", "series_id": other["series_id"], "weight": 100}])

    with pytest.raises(removal.BenchmarkInUse, match="Remove that benchmark first"):
        removal.delete_benchmark(conn, held["portfolio_id"])
    assert definitions.benchmark_by_procode(conn, "TEST_HELD2") is not None


def test_an_adopted_entity_with_other_series_stays_whole(conn):
    entity = get_or_create_entity_id(conn, "TEST_ADOPTED", "index", name="A real index")
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO series_registry (entity_id, field, domain, source, frequency) "
        "VALUES (%s, 'PX_LAST', 'prices', 'bloomberg', 'daily')", (entity,))
    identifiers = _count(conn, "SELECT COUNT(*) AS n FROM dim_entity_identifiers WHERE entity_id = %s", entity)
    bench = definitions.ensure_benchmark(conn, "TEST_ADOPTED", "Adopts it")
    assert bench["entity_id"] == entity

    result = removal.delete_benchmark(conn, bench["portfolio_id"])

    assert result["removed"]["dim_entity"] == 0 and result["removed"]["series_registry"] == 1
    assert _count(conn, "SELECT COUNT(*) AS n FROM dim_entity WHERE entity_id = %s", entity) == 1
    assert _count(conn, "SELECT COUNT(*) AS n FROM dim_entity_identifiers WHERE entity_id = %s",
                  entity) == identifiers
    assert _count(conn, "SELECT COUNT(*) AS n FROM series_registry WHERE entity_id = %s", entity) == 1
