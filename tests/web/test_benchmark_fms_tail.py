# tests/web/test_benchmark_fms_tail.py
# ---------------------------------------------------------------
# The house fund of the Benchmarks panel: the SBS valor cuota series
# plus the FMS dates after its last one, and the control date cut at
# the index's last level. The stitch is tested without a database; the
# tail query and the cut need a scratch PostgreSQL database
# (PAP_TEST_DBNAME) and are SKIPPED without one - same contract as
# tests/web/test_windows_benchmarks.py.
# ---------------------------------------------------------------

import datetime as dt
import os

import pandas as pd
import psycopg
import pytest
from psycopg.rows import dict_row

from src.db.bootstrap import create_schema
from src.db.queries import get_or_create_entity_id
from src.pipelines.analytics.benchmark import definitions
from web.api.services.benchmarks import _control, _fms_tail, _fund_levels

D1, D2, D3, D4 = (dt.date(2026, 1, d) for d in (5, 6, 7, 8))


def test_fund_levels_adds_the_tail_inside_the_bounds():
    sbs = pd.DataFrame({"series_id": [1, 1], "date": [D2, D1], "price": [11.0, 10.0]})
    tail = {D3: 12.0, D4: 13.0}
    assert _fund_levels(sbs, tail).to_dict() == {D1: 10.0, D2: 11.0, D3: 12.0, D4: 13.0}
    # A window that ends before the tail does not reach into it.
    assert list(_fund_levels(sbs, tail, D1, str(D3)).index) == [D1, D2, D3]
    assert _fund_levels(sbs.iloc[0:0], {}).empty


# ---- database half -------------------------------------------------------

DBNAME = os.environ.get("PAP_TEST_DBNAME")
needs_db = pytest.mark.skipif(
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


def _series(conn, procode: str, prices: dict) -> tuple[int, int]:
    """A fund entity with its SBS series: (entity_id, series_id)."""
    cur = conn.cursor()
    entity = get_or_create_entity_id(conn, procode, "fund", name=procode)
    cur.execute(
        "INSERT INTO series_registry (entity_id, field, domain, source, frequency, status) "
        "VALUES (%s, 'PX_LAST', 'prices', 'sbs_spp', 'daily', 'active') RETURNING series_id",
        (entity,))
    series_id = cur.fetchone()["series_id"]
    for day, px in prices.items():
        cur.execute("INSERT INTO fact_prices (series_id, date, price, source) "
                    "VALUES (%s, %s, %s, 'sbs_spp')", (series_id, day, px))
    return entity, series_id


def _own_account(conn, procode: str, cuotas: dict, entity: int | None = None) -> None:
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO dim_portfolio (procode, source, portfolio_type, status, parent_entity_id) "
        "VALUES (%s, 'fms', 'own_account', 'active', %s) RETURNING portfolio_id",
        (procode, entity))
    pid = cur.fetchone()["portfolio_id"]
    for day, cuota in cuotas.items():
        cur.execute(
            "INSERT INTO fact_portfolio_valuation (portfolio_id, date, source, valor_cuota, "
            "valor_cartera) VALUES (%s, %s, 'fms', %s, 1000)", (pid, day, cuota))


@needs_db
def test_the_tail_is_the_linked_own_account_after_the_last_sbs_date(conn):
    entity, series_id = _series(conn, "TEST_TAIL_FUND", {D1: 10.0, D2: 11.12345678})
    # An own account with the same figures but no link is not the fund.
    _own_account(conn, "TEST_TAIL_UNLINKED", {D2: 11.12345678, D3: 99.0})
    assert _fms_tail(conn, series_id) == {}
    # The linked one is: D1 and D2 are the SBS's, D3 and D4 come from FMS.
    _own_account(conn, "TEST_TAIL_LINKED", {D1: 10.0, D2: 11.12345678, D3: 12.0, D4: 13.0},
                 entity)
    assert _fms_tail(conn, series_id) == {D3: 12.0, D4: 13.0}

    # The SBS publishes D3 with another figure: the two sources disagree
    # on the seam, so the FMS date after it is not used.
    conn.cursor().execute("INSERT INTO fact_prices (series_id, date, price, source) "
                          "VALUES (%s, %s, 12.5, 'sbs_spp')", (series_id, D3))
    assert _fms_tail(conn, series_id) == {}


@needs_db
def test_the_control_date_stops_at_the_last_index_level(conn):
    bench = definitions.ensure_benchmark(conn, "TEST_TAIL_BENCH", "Tail bench")
    dates = [D1, D2, D4]
    assert _control(conn, bench["series_id"], dates) == D4       # no level at all
    cur = conn.cursor()
    for day in (D1, D2, D3):
        cur.execute("INSERT INTO fact_prices (series_id, date, price, source) "
                    "VALUES (%s, %s, 100, 'model')", (bench["series_id"], day))
    # The index reached D3, which the fund's grid does not have: D2.
    assert _control(conn, bench["series_id"], dates) == D2
    cur.execute("INSERT INTO fact_prices (series_id, date, price, source) "
                "VALUES (%s, %s, 100, 'model')", (bench["series_id"], D4))
    assert _control(conn, bench["series_id"], dates) == D4
