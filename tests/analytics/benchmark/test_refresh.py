# tests/analytics/benchmark/test_refresh.py
# ---------------------------------------------------------------
# The benchmarks follow their prices: which ones a load rebuilds, that a
# benchmark that fails never fails the load, and that every load asks.
# The queries need a scratch PostgreSQL database (PAP_TEST_DBNAME) and
# run in a transaction that is rolled back.
# ---------------------------------------------------------------

import datetime as dt
import os
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.rows import dict_row

from src.db.bootstrap import create_schema
from src.pipelines.analytics.benchmark import definitions
from src.pipelines.analytics.benchmark import run as benchmark_run
from src.pipelines.analytics.benchmark.materialize import materialize
# The real one, before tests/conftest.py replaces it.
from src.pipelines.analytics.benchmark.run import refresh_for_sources

DBNAME = os.environ.get("PAP_TEST_DBNAME")
needs_db = pytest.mark.skipif(
    not DBNAME, reason="set PAP_TEST_DBNAME to a scratch database to run the DB tests")


@pytest.fixture
def fake(monkeypatch):
    @contextmanager
    def connection():
        yield object()

    built = []

    def build(conn, portfolio_id):
        if portfolio_id == 2:
            raise ValueError("'x' has no price at or before the effective date")
        built.append(portfolio_id)

    monkeypatch.setattr(benchmark_run, "get_connection", connection)
    monkeypatch.setattr(benchmark_run, "materialize", build)
    monkeypatch.setattr(definitions, "benchmarks_using", lambda conn, sources: [
        {"portfolio_id": i, "procode": f"B{i}"} for i in (1, 2, 3)] if "lva" in sources else [])
    return built


def test_one_benchmark_that_fails_does_not_hold_the_others_back(fake):
    assert refresh_for_sources("lva") == {"rebuilt": ["B1", "B3"], "failed": ["B2"]}
    assert fake == [1, 3]


def test_a_source_no_benchmark_uses_rebuilds_nothing(fake):
    assert refresh_for_sources("sbs") == {"rebuilt": [], "failed": []}
    assert fake == []


def test_a_database_that_does_not_answer_does_not_fail_the_load(fake, monkeypatch):
    def down(conn, sources):
        raise RuntimeError("database went away")

    monkeypatch.setattr(definitions, "benchmarks_using", down)
    assert refresh_for_sources("lva") == {"rebuilt": [], "failed": []}


def test_an_lva_range_refreshes_once_and_an_empty_one_does_not(monkeypatch, refreshed):
    from src.pipelines.prices.lva import run as lva
    from src.scrapers import lva as scraper

    class Path:
        def __init__(self, there):
            self.there = there

        def exists(self):
            return self.there

    monkeypatch.setattr(scraper, "daily_path", lambda day: Path(day.year == 2026))
    monkeypatch.setattr(lva, "_run_day", lambda day=None: day)
    assert len(lva.run_range(dt.date(2026, 11, 2), dt.date(2026, 11, 6))) == 5
    assert refreshed == [("lva",)]
    assert lva.run_range(dt.date(2025, 11, 2), dt.date(2025, 11, 6)) == []
    assert refreshed == [("lva",)]
    lva.run(dt.date(2026, 11, 9))
    assert refreshed == [("lva",)] * 2


def test_the_sbs_files_refresh_once_for_all_of_them(monkeypatch, refreshed):
    from src.pipelines.prices.sbs import registry

    ran = []
    monkeypatch.setattr(registry.importlib, "import_module", lambda path: type(
        "Module", (), {"run": staticmethod(lambda **kwargs: ran.append(path))}))
    registry.run_sbs_pipelines(dt.date(2026, 11, 26))
    assert len(ran) == len(registry.SBS_PIPELINES) and refreshed == [("sbs",)]


# ---- The queries ------------------------------------------------------------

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


def _series(conn, procode, source, prices):
    from src.db.queries import get_or_create_entity_id
    entity = get_or_create_entity_id(conn, procode, "index", procode)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO series_registry (entity_id, field, domain, source, frequency, "
        "default_start_date, status) VALUES (%s, 'PX_LAST', 'prices', %s, 'daily', %s, 'active') "
        "RETURNING series_id", (entity, source, dt.date(2026, 1, 1)))
    series_id = cur.fetchone()["series_id"]
    for day, price in prices.items():
        cur.execute("INSERT INTO fact_prices (series_id, date, price, source) VALUES (%s, %s, %s, %s)",
                    (series_id, day, price, source))
    return series_id


@needs_db
def test_the_benchmarks_of_a_source_and_how_far_their_prices_go(conn):
    d1, d2, d3 = dt.date(2026, 1, 2), dt.date(2026, 1, 5), dt.date(2026, 1, 6)
    asset = _series(conn, "TEST_REFRESH_ASSET", "test_a", {d1: 10.0, d2: 11.0})
    fx = _series(conn, "TEST_REFRESH_FX", "test_fx", {d1: 3.0, d2: 3.0, d3: 3.3})
    bench = definitions.ensure_benchmark(conn, "TEST_REFRESH", "Test refresh")
    pid = bench["portfolio_id"]
    assert definitions.prices_through(conn, pid) is None
    definitions.add_version(
        conn, pid, effective_from=d1, method="buy_and_hold", change_type="initial", reason="test",
        constituents=[{"label": "x", "series_id": asset, "weight": 100, "fx_series_id": fx}])

    names = lambda *sources: [b["procode"] for b in definitions.benchmarks_using(conn, sources)]
    assert names("test_a") == ["TEST_REFRESH"] and names("test_fx") == ["TEST_REFRESH"]
    assert names("test_a", "test_fx") == ["TEST_REFRESH"] and names("test_other") == []

    # The conversion leg reaches d3 and opens no date of its own: what the
    # screen compares with the index is exactly where a rebuild ends it.
    assert definitions.prices_through(conn, pid) == d2 == materialize(conn, pid)["to"]
    conn.cursor().execute(
        "INSERT INTO fact_prices (series_id, date, price, source) VALUES (%s, %s, 12, 'test_a')", (asset, d3))
    assert definitions.prices_through(conn, pid) == d3 == materialize(conn, pid)["to"]
