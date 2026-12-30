# tests/web/test_windows_benchmarks.py
# ---------------------------------------------------------------
# The benchmark rows of the SPP return tables: an index assigned to a
# house fund appears in that fund's block with its own returns and the
# house's excess over it, its levels forward-filled onto the SPP grid.
# The return arithmetic is tested without a database; the rows need a
# scratch PostgreSQL database (PAP_TEST_DBNAME) and are SKIPPED without
# one - same contract as tests/analytics/benchmark/test_changelog.py.
# ---------------------------------------------------------------

import datetime as dt
import os

import psycopg
import pytest
from psycopg.rows import dict_row

from src.db.bootstrap import create_schema
from src.db.queries import get_or_create_entity_id
from src.pipelines.analytics.benchmark import definitions
from src.pipelines.prices.sbs.valor_cuota import afps
import io

from web.api.services import spp
from web.api.services.spp import (LEVEL_KEYS, _benchmark_rows, _window_returns, house_ranks,
                                  window_matrices)

D1, D2, D3, D4, D5 = (dt.date(2026, 1, d) for d in (5, 6, 7, 8, 9))


def test_window_returns_from_the_levels_at_the_reference_dates():
    v = {"t": 110.0, "t1": 100.0, "t2": 90.0, "month": 100.0, "month1": 80.0,
         "m3": 100.0, "a3": 100.0, "year": 100.0, "year1": 50.0}
    r = _window_returns(v)
    assert r["level"] == 110.0
    assert r["d0"] == pytest.approx(0.10)
    assert r["d1"] == pytest.approx(100 / 90 - 1)
    assert r["mtd"] == pytest.approx(0.10)
    assert r["m1"] == pytest.approx(0.25)
    assert r["a1"] == pytest.approx(1.0)
    assert r["a3"] == pytest.approx(1.1 ** (1 / 3) - 1)
    # Windows without a base are None, never zero.
    assert r["d2"] is None and r["m6"] is None and r["a10"] is None


def test_the_house_is_ranked_per_window_among_the_afps_alone():
    absolute = [
        {"afp": "A", "fund": 2, "values": {"mtd": 0.03, "m6": 0.10, "ytd": None, "level": 9.0}},
        {"afp": "HOUSE", "fund": 2, "values": {"mtd": 0.02, "m6": 0.10, "ytd": None, "level": 8.0}},
        {"afp": "B", "fund": 2, "values": {"mtd": 0.01, "m6": None, "ytd": 0.2, "level": 7.0}},
        {"afp": "Index", "fund": 2, "benchmark": True,
         "values": {"mtd": 0.05, "m6": 0.09, "ytd": 0.3}},
        {"afp": "A", "fund": 3, "values": {"mtd": 0.01, "m6": 0.01, "ytd": 0.01}},   # no house fund
        {"afp": "HOUSE", "fund": 1, "values": {"mtd": 0.01, "m6": 0.02, "ytd": 0.03}},
    ]
    ranks = house_ranks(absolute, "HOUSE", ["mtd", "m6", "ytd"])
    # One reading per fund the house operates; the index that beat every
    # AFP in the month is a row of the table, not a competitor.
    assert [sorted(r) for r in ranks] == [["fund", "of", "values"]] * 2
    assert [r["fund"] for r in ranks] == [1, 2]
    # One more than the AFPs that returned more: a tie shares the place, an
    # AFP without a return does not compete, and no return means no rank.
    assert ranks[1]["values"] == {"mtd": 2, "m6": 1, "ytd": None}
    assert ranks[1]["of"] == {"mtd": 3, "m6": 2, "ytd": None}
    # Alone in its fund, the house is first of one.
    assert ranks[0]["values"] == {"mtd": 1, "m6": 1, "ytd": 1}
    assert ranks[0]["of"] == {"mtd": 1, "m6": 1, "ytd": 1}
    assert house_ranks(absolute, "NOBODY", ["mtd"]) == []


MATRIX_ROWS = [
    {"afp": "A", "fund": 2, "values": {"ytd": 0.05, "a3": 0.04, "a5": None, "a10": 0.01, "mtd": 9}},
    {"afp": "HOUSE", "fund": 2, "values": {"ytd": 0.06, "a3": 0.03, "a5": 0.02, "a10": None, "mtd": 9}},
    {"afp": "Index", "fund": 2, "benchmark": True, "procode": "IDX",
     "values": {"ytd": 0.04, "a3": None, "a5": None, "a10": None}},
    {"afp": "HOUSE", "fund": 3, "values": {"ytd": 0.1, "a3": 0.1, "a5": 0.1, "a10": 0.1}},
    {"afp": "A", "fund": 1, "values": {"ytd": 0.1, "a3": 0.1, "a5": 0.1, "a10": 0.1}},   # no house fund
]
MATRIX_COLUMNS = [["mtd", "MTD", "bps"], ["ytd", "YTD", "pct"], ["a3", "3Y", "pct"],
                  ["a5", "5Y", "pct"], ["a10", "10Y", "pct"]]


def test_the_return_matrices_are_the_tables_in_four_windows():
    m = window_matrices(MATRIX_ROWS, "HOUSE", MATRIX_COLUMNS)
    assert m["columns"] == [["ytd", "YTD"], ["a3", "3Y"], ["a5", "5Y"], ["a10", "10Y"]]
    assert [b["fund"] for b in m["relative"]] == [2, 3]         # the funds the house operates

    relative = m["relative"][0]["series"]
    assert [(s["name"], s["label"], s["role"]) for s in relative] == [
        ("A", "HOUSE minus A", "relative")]                     # no bar for the index here
    assert relative[0]["values"] == {"ytd": pytest.approx(0.01), "a3": pytest.approx(-0.01),
                                     "a5": None, "a10": None}   # None where a side is missing

    absolute = m["absolute"][0]["series"]
    assert [(s["name"], s["role"]) for s in absolute] == [("HOUSE", "house"), ("A", "afp")]
    assert absolute[0]["values"] == {"ytd": 0.06, "a3": 0.03, "a5": 0.02, "a10": None}

    house, index, excess = m["benchmark"][0]["series"]
    assert [(s["name"], s["role"]) for s in (house, index, excess)] == [
        ("HOUSE", "house"), ("Index", "benchmark"), ("Excess", "excess")]
    assert (index["procode"], excess["label"]) == ("IDX", "HOUSE minus Index")
    assert excess["values"] == {"ytd": pytest.approx(0.02), "a3": None, "a5": None, "a10": None}
    # A fund without a benchmark keeps its row, with nothing to draw.
    assert m["benchmark"][1] == {"fund": 3, "series": []}
    assert m["relative"][1]["series"] == [] and len(m["absolute"][1]["series"]) == 1


def test_a_return_matrix_downloads_as_a_small_excel_table(monkeypatch):
    from openpyxl import load_workbook
    monkeypatch.setattr(spp, "windows", lambda day, metric: {
        "control": "2026-11-26",
        "matrices": window_matrices(MATRIX_ROWS, "HOUSE", MATRIX_COLUMNS)})

    data, control = spp.window_matrix_xlsx(None, "benchmark")
    sheet = load_workbook(io.BytesIO(data)).active
    assert control == "2026-11-26" and sheet.title == "Fund vs benchmark"
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[0] == ("Fund", "Series", "YTD", "3Y", "5Y", "10Y")
    assert [r[:3] for r in rows[1:]] == [
        ("Fund 2", "HOUSE", 0.06), ("Fund 2", "Index", 0.04),
        ("Fund 2", "HOUSE minus Index", pytest.approx(0.02))]
    assert rows[2][3:] == (None, None, None)                    # an empty cell, not a zero
    assert sheet["C2"].number_format == "0.00%"

    relative = load_workbook(io.BytesIO(spp.window_matrix_xlsx(None, "relative")[0])).active
    assert [r[:2] for r in relative.iter_rows(min_row=2, values_only=True)] == [
        ("Fund 2", "HOUSE minus A")]
    with pytest.raises(ValueError, match="not a return matrix"):
        spp.window_matrix_xlsx(None, "levels")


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


def _levels(conn, series_id, prices):
    cur = conn.cursor()
    for day, px in prices.items():
        cur.execute("INSERT INTO fact_prices (series_id, date, price, source) "
                    "VALUES (%s, %s, %s, 'model')", (series_id, day, px))


REF = {"t": D4, "t1": D3, "t2": D2, "t3": D1, "t4": None, "t5": None,
       "month": D1, "month1": None, "month2": None, "year": None, "year1": None,
       "fy": None, "m3": None, "m6": None, "m12": None, "a3": None, "a5": None, "a10": None}
HOUSE = {"d0": 0.01, "d1": 0.0, "d2": None, "mtd": 0.03}


@needs_db
def test_an_assigned_benchmark_becomes_a_row_of_its_fund(conn):
    bench = definitions.ensure_benchmark(conn, "TEST_BENCH_F2", "Bench F2")
    _levels(conn, bench["series_id"], {D1: 100.0, D2: 101.0, D3: 102.0, D4: 104.0})
    fund = get_or_create_entity_id(conn, afps.procode(afps.house_afp(), 2), "fund",
                                   name="House fund 2")
    definitions.assign(conn, bench["portfolio_id"], fund)

    levels, absolute, relative = _benchmark_rows(conn, REF, {2: HOUSE})
    assert [(r["afp"], r["fund"], r["benchmark"], r["procode"]) for r in absolute] == [
        ("Bench F2", 2, True, "TEST_BENCH_F2")]
    r = absolute[0]["values"]
    assert r["level"] == 104.0
    assert r["d0"] == pytest.approx(104 / 102 - 1)
    assert r["mtd"] == pytest.approx(0.04)
    assert r["m3"] is None
    assert levels[0]["values"]["t"] == 104.0 and set(levels[0]["values"]) == set(LEVEL_KEYS)
    # The relative row is the HOUSE's excess over the index, None where
    # either side is missing.
    x = relative[0]["values"]
    assert relative[0]["absolute"] is False
    assert x["d0"] == pytest.approx(0.01 - (104 / 102 - 1))
    assert x["mtd"] == pytest.approx(0.03 - 0.04)
    assert x["d2"] is None
    assert "level" not in x


@needs_db
def test_levels_are_carried_forward_onto_the_spp_grid(conn):
    bench = definitions.ensure_benchmark(conn, "TEST_BENCH_F1", "Bench F1")
    _levels(conn, bench["series_id"], {D1: 100.0, D3: 103.0})          # no print on D2, D4
    fund = get_or_create_entity_id(conn, afps.procode(afps.house_afp(), 1), "fund",
                                   name="House fund 1")
    definitions.assign(conn, bench["portfolio_id"], fund)

    _, absolute, _ = _benchmark_rows(conn, REF, {})
    v = absolute[0]["values"]
    assert v["level"] == 103.0                       # D4 reads D3's level
    assert v["d0"] == pytest.approx(0.0)             # D4 vs D3: the same print
    assert v["d1"] == pytest.approx(0.03)            # D3 vs D2 (= D1's level)
    assert absolute[0]["fund"] == 1


@needs_db
def test_unassigned_or_unmaterialized_benchmarks_add_no_rows(conn):
    loose = definitions.ensure_benchmark(conn, "TEST_LOOSE", "No fund")
    _levels(conn, loose["series_id"], {D1: 100.0, D4: 101.0})
    empty = definitions.ensure_benchmark(conn, "TEST_EMPTY_F3", "No levels yet")
    fund = get_or_create_entity_id(conn, afps.procode(afps.house_afp(), 3), "fund",
                                   name="House fund 3")
    definitions.assign(conn, empty["portfolio_id"], fund)

    levels, absolute, relative = _benchmark_rows(conn, REF, {3: HOUSE})
    assert [r["procode"] for r in absolute] == ["TEST_EMPTY_F3"]
    assert absolute[0]["values"]["level"] is None     # assigned, nothing printed yet: a dash
    assert all(v is None for v in relative[0]["values"].values())
    assert levels[0]["values"]["t"] is None


@needs_db
def test_the_benchmark_control_date_is_the_asked_day_capped_at_the_index(conn):
    # A day asked for snaps to the fund's grid and never runs past the
    # index's last level; with no day it is the latest date both have.
    from web.api.services.benchmarks import _control
    d1, d2, d3, d4 = (dt.date(2026, 1, d) for d in (5, 6, 7, 8))
    bench = definitions.ensure_benchmark(conn, "TEST_CONTROL_DAY", "Control day")
    grid = [d1, d2, d4]
    assert _control(conn, bench["series_id"], grid, d3) == d2      # no level at all: the grid
    assert _control(conn, bench["series_id"], grid, dt.date(2025, 12, 31)) is None
    _levels(conn, bench["series_id"], {d1: 100, d2: 101, d3: 102})
    assert _control(conn, bench["series_id"], grid) == d2          # the index stops at d3
    assert _control(conn, bench["series_id"], grid, str(d4)) == d2
    assert _control(conn, bench["series_id"], grid, d1) == d1


@needs_db
def test_a_level_stored_off_the_index_calendar_is_never_read(conn):
    # What a build from before the calendar left: a close on Saturday 31/10,
    # after the fund's last one of the fiscal year. The fiscal year of the
    # index starts from Friday's level in every reader, as the fund's does.
    from web.api.services import benchmarks as svc
    from web.api.services.spp import _levels_at_or_before
    fri, sat, mon = dt.date(2026, 10, 30), dt.date(2026, 10, 31), dt.date(2026, 11, 2)
    bench = definitions.ensure_benchmark(conn, "TEST_OFF_CAL", "Off the calendar")
    _levels(conn, bench["series_id"], {fri: 100.0, sat: 101.0, mon: 102.0})
    sid = bench["series_id"]

    assert _levels_at_or_before(conn, [sid], [fri, sat, mon])[sid] == {fri: 100.0, sat: 100.0, mon: 102.0}
    assert svc._own_dates(conn, sid) == [fri, mon]
    summary = svc._summary(conn, definitions.benchmark_by_procode(conn, "TEST_OFF_CAL"))
    assert (summary["points"], summary["from"], summary["to"]) == (2, str(fri), str(mon))
    # A Saturday that is the last stored level does not move the control date.
    cur = conn.cursor()
    cur.execute("DELETE FROM fact_prices WHERE series_id = %s AND date = %s", (sid, mon))
    assert svc._control(conn, sid, [fri, mon]) == fri
