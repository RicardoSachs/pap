# tests/prices/sbs/valor_cuota/test_extract.py
# ---------------------------------------------------------------
# Pins down the extract helpers. No DB, no SBS.
#
#   - _num treats NaN (an empty Excel cell) as "no value": letting it
#     through would create fact rows with NaN prices
#   - parse_history reads the SBS layout (merged fund groups on row 3,
#     AFP names on row 4) into long rows, drops empty cells, and
#     accumulates unknown AFPs instead of raising
#   - text dates in a re-saved workbook are read day-first
# ---------------------------------------------------------------

import datetime as dt
import io

import pytest
from openpyxl import Workbook

from src.pipelines.prices.sbs.valor_cuota.extract import _num, parse_history


def test_num_nan_is_none():
    assert _num(float("nan")) is None


def test_num_accepts_typed_and_text():
    assert _num(25.5) == 25.5
    assert _num("1,234.5") == 1234.5
    assert _num("n.d.") is None
    assert _num("") is None
    assert _num(True) is None


def _xls(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Valor cuota diario"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


SBS_ROWS = [
    ["title"],
    [None],
    [None, "Fondo Tipo 2", None],        # row 3: merged group headers
    [None, "PROFUTURO", "AFP DESCONOCIDA"],
    [dt.date(2026, 8, 27), 277.4, 99.9],
    [dt.date(2026, 8, 28), 277.9, None],  # empty cell -> no row
]


def test_parse_history_long_rows_and_empty_cells():
    df = parse_history(_xls(SBS_ROWS))
    # Only PROFUTURO resolves; the empty cell on the 28th produces no row.
    assert len(df) == 2
    assert set(df["afp"]) == {"profuturo"}
    assert set(df["fondo"]) == {2}
    assert df.set_index("date").at[dt.date(2026, 8, 27), "valor_cuota"] == 277.4


def test_parse_history_accumulates_unknown_afps():
    seen: set = set()
    parse_history(_xls(SBS_ROWS), seen)
    assert seen == {"AFP DESCONOCIDA"}


def test_parse_history_text_dates_are_dayfirst():
    # A re-saved workbook can bring the date column as dd/mm TEXT: without
    # dayfirst, '05/08/1993' would silently land on May 8.
    rows = [r[:] for r in SBS_ROWS[:4]] + [["05/08/1993", 10.0, None]]
    df = parse_history(_xls(rows))
    assert list(df["date"]) == [dt.date(1993, 8, 5)]


# ---- The AUM history: a file of ours, in the same layout ----------------

def _own_xls(rows, sheet="Hoja1"):
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


AUM_ROWS = [
    ["AUM por fondo"],                    # free title rows, any number
    [None, "Fondo Tipo 2", None, "Fondo Tipo 3"],
    ["Fecha", "PROFUTURO", "HABITAT", "PROFUTURO"],
    [dt.date(2026, 8, 27), 9_000_000_000.5, 13_000_000_000.0, None],
    ["total", "x", "y", "z"],             # not a date: skipped
]


def test_parse_history_reads_the_aum_file_from_any_sheet_and_header_row():
    df = parse_history(_own_xls(AUM_ROWS), metric="fondo")
    assert list(df.columns) == ["afp", "fondo", "fondo_soles", "date"]
    got = {(a, f): v for a, f, v in zip(df["afp"], df["fondo"], df["fondo_soles"])}
    assert got == {("profuturo", 2): 9_000_000_000.5, ("habitat", 2): 13_000_000_000.0}


def test_parse_history_aum_without_fund_row_says_what_is_expected():
    with pytest.raises(ValueError, match="Fondo Tipo"):
        parse_history(_own_xls([["Fecha", "PROFUTURO"], [dt.date(2026, 8, 27), 1.0]]),
                      metric="fondo")


def test_parse_history_refuses_a_metric_without_history():
    with pytest.raises(ValueError, match="cuotas"):
        parse_history(_own_xls(AUM_ROWS), metric="cuotas")


def test_the_template_is_read_back_whole_by_the_reader():
    # The template and the drawing come from one grid; the reader must take
    # every example cell of it, for both metrics.
    from src.pipelines.prices.sbs.valor_cuota import afps, template
    cells = sum(1 for a in afps.afps() for f in afps.funds() if afps.operates(a["key"], f))
    for metric, col in (("fondo", "fondo_soles"), ("valor_cuota", "valor_cuota")):
        layout = template.history_layout(metric)
        days = sum(1 for row in layout["rows"] if row[0]["kind"] == "date")
        df = parse_history(template.history_template(metric), metric=metric)
        assert len(df) == cells * days and col in df.columns
