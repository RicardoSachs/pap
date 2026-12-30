# tests/web/test_series_benchmarks.py
# ---------------------------------------------------------------
# The benchmark lines of /api/spp/series are opt-in: a reader that
# does not ask for them (the PDF report, anything outside the
# dashboard) gets the AFPs only. No database: the registry, the
# prices and the assignments are stand-ins.
# ---------------------------------------------------------------

import contextlib
import datetime as dt

import pandas as pd
import pytest

from web.api.services import spp

D1, D2 = dt.date(2026, 11, 2), dt.date(2026, 11, 3)
QUOTES = {1: [(D1, 10.0), (D2, 11.0)], 9: [(D2, 100.0)]}


@pytest.fixture
def book(monkeypatch):
    """One fund, one AFP (series 1) and one assigned benchmark (series 9)."""
    asked = []

    def prices(series, date_from=None, date_to=None, dates=None):
        rows = [(s["series_id"], d, p) for s in series for d, p in QUOTES.get(s["series_id"], [])]
        return pd.DataFrame(rows, columns=["series_id", "date", "price"])

    def assigned(conn):
        asked.append(conn)
        return {2: [{"series_id": 9, "procode": "TEST_BM", "display_name": "Test benchmark"}]}

    monkeypatch.setattr(spp.afps, "funds", lambda: [2])
    monkeypatch.setattr(spp.afps, "names", lambda: ["HOUSE"])
    monkeypatch.setattr(spp, "_registry",
                        lambda metrics, funds=None, names=None: [{"afp": "HOUSE", "series_id": 1}])
    monkeypatch.setattr(spp, "_prices", prices)
    monkeypatch.setattr(spp, "get_connection", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(spp, "_assigned_benchmarks", assigned)
    return asked


def test_the_default_answer_carries_the_afps_only(book):
    out = spp.series(2, ["HOUSE"], "valor_cuota")
    assert out["series"] == [{"afp": "HOUSE", "points": [[str(D1), 10.0], [str(D2), 11.0]]}]
    assert book == []                                # the assignments are not even read


def test_benchmarks_come_flagged_when_asked_for(book):
    out = spp.series(2, ["HOUSE"], "valor_cuota", benchmarks=True)
    assert [s["afp"] for s in out["series"]] == ["HOUSE", "Test benchmark"]
    bench = out["series"][1]
    assert bench["benchmark"] is True and bench["procode"] == "TEST_BM"
    assert bench["points"] == [[str(D2), 100.0]]
    assert "benchmark" not in out["series"][0]


def test_a_benchmark_line_ends_where_the_afp_lines_do(book, monkeypatch):
    # The index quoted one day after the last unit value: that level is not
    # drawn, or the line would close on a return the windows tables - read
    # at the last unit value - do not show.
    later = dt.date(2026, 11, 4)
    monkeypatch.setitem(QUOTES, 9, [(D1, 99.0), (D2, 100.0), (later, 101.0)])
    out = spp.series(2, ["HOUSE"], "valor_cuota", benchmarks=True)
    assert out["series"][1]["points"] == [[str(D1), 99.0], [str(D2), 100.0]]


def test_a_benchmark_is_drawn_whole_when_no_afp_line_has_data(book, monkeypatch):
    monkeypatch.setitem(QUOTES, 1, [])
    out = spp.series(2, ["HOUSE"], "valor_cuota", benchmarks=True)
    assert out["series"][0]["points"] == []
    assert out["series"][1]["points"] == [[str(D2), 100.0]]


def test_an_index_has_no_fund_size(book):
    other = next(m for m in spp.afps.METRIC_FIELD if m != "valor_cuota")
    out = spp.series(2, ["HOUSE"], other, benchmarks=True)
    assert [s["afp"] for s in out["series"]] == ["HOUSE"]
