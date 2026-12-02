# tests/prices/lva/test_pipeline.py
# ---------------------------------------------------------------
# LVA indices: the two readers and the transform. No DB, no portal.
#
# What is being pinned down:
#   - the daily CSV is text scraped from the portal: Peruvian numbers
#     ('1.234,56'), accented headers, 'DTD (%)' -> retorno; the date
#     is the file's, and a column the source lacks (moneda) is NULL
#   - the history export is SpreadsheetML with plain numbers and its
#     own Fecha; rows without a date are dropped
#   - only tickers with a registered series produce facts, one row
#     per mapped field WITH a value
# ---------------------------------------------------------------

import datetime as dt

import pandas as pd

from src.pipelines.prices.lva import extract
from src.pipelines.prices.lva.transform import FACT_COLUMNS, transform

DAY = dt.date(2026, 11, 27)

DAILY_CSV = (
    "Nombre,Ticker,Familia,Quiebre,Índice,DTD (%),Tir,Cupón,Monto,Plazo,"
    "Duración,Emisiones,Precio,Spread,Fecha\n"
    'Gobierno Global,LKPGBA0,Gobierno,Global,"1.234,56","0,12","6,45","5,9",'
    '"120.000.000,5","8,2","5,31",14,"101,25","0,8",2026-11-27\n'
    'Corporativo,LKPCBA0,Corporativo,Global,"987,1","-0,05",,,,,,7,,,2026-11-27\n'
    "Sin ticker,,X,Y,1,1,1,1,1,1,1,1,1,1,2026-11-27\n"
)

HISTORY_XML = """<?xml version="1.0"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"
          xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
 <Worksheet ss:Name="h"><Table>
  <Row><Cell><Data ss:Type="String">Fecha</Data></Cell><Cell><Data ss:Type="String">Ticker</Data></Cell><Cell><Data ss:Type="String">Índice</Data></Cell><Cell><Data ss:Type="String">Tir</Data></Cell><Cell><Data ss:Type="String">Moneda</Data></Cell></Row>
  <Row><Cell><Data ss:Type="DateTime">2007-08-01T00:00:00.000</Data></Cell><Cell><Data ss:Type="String">LKPGBA0</Data></Cell><Cell><Data ss:Type="Number">100.5</Data></Cell><Cell><Data ss:Type="Number">6.1</Data></Cell><Cell><Data ss:Type="String">PEN</Data></Cell></Row>
  <Row><Cell><Data ss:Type="String">total</Data></Cell><Cell><Data ss:Type="String">LKPGBA0</Data></Cell><Cell><Data ss:Type="Number">1</Data></Cell><Cell><Data ss:Type="Number">1</Data></Cell><Cell><Data ss:Type="String">PEN</Data></Cell></Row>
 </Table></Worksheet>
</Workbook>
"""

SERIES = [
    {"procode": "LKPGBA0_NOT_LVA", "field": "PX_LAST", "series_id": 99},
    {"procode": "LVA_LKPGBA0", "field": "PX_LAST", "series_id": 1},
    {"procode": "LVA_LKPGBA0", "field": "YTM", "series_id": 2},
    {"procode": "LVA_LKPGBA0", "field": "DURATION", "series_id": 3},
    {"procode": "LVA_LKPGBA0", "field": "PX_CLEAN_PCT", "series_id": 4},
]


def _daily(tmp_path, monkeypatch) -> pd.DataFrame:
    path = tmp_path / "Indices_RF_PE_20261127.csv"
    path.write_text(DAILY_CSV, encoding="utf-8-sig")
    monkeypatch.setattr(extract, "daily_path", lambda d: path)
    return extract.read_daily(DAY)


def test_read_daily(tmp_path, monkeypatch):
    df = _daily(tmp_path, monkeypatch)
    assert list(df.columns) == extract.STG_COLUMNS
    assert list(df["ticker"]) == ["LKPGBA0", "LKPCBA0"]      # blank ticker dropped
    row = df.iloc[0]
    assert row["indice"] == 1234.56
    assert row["retorno"] == 0.12
    assert row["monto"] == 120_000_000.5
    assert row["emisiones"] == 14
    assert row["moneda"] is None                              # not in the daily table
    assert row["date"] == DAY and row["channel"] == "daily_csv"
    assert df.iloc[1]["retorno"] == -0.05
    assert pd.isna(df.iloc[1]["tir"])                         # blank cell -> NULL


def test_read_daily_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(extract, "daily_path", lambda d: tmp_path / "nope.csv")
    df = extract.read_daily(DAY)
    assert df.empty and list(df.columns) == extract.STG_COLUMNS


def test_read_history(tmp_path):
    path = tmp_path / "LKPGBA0.xls"
    path.write_text(HISTORY_XML, encoding="utf-8")
    df = extract.read_history(path)
    assert len(df) == 1                                       # the dateless row is dropped
    row = df.iloc[0]
    assert row["date"] == dt.date(2007, 8, 1)
    assert row["indice"] == 100.5 and row["tir"] == 6.1
    assert row["moneda"] == "PEN" and row["spread"] is None
    assert row["channel"] == "history_xml"


def test_transform(tmp_path, monkeypatch):
    out = transform(_daily(tmp_path, monkeypatch), SERIES).set_index("series_id")
    # LKPCBA0 has no series: staged, not loaded.
    assert sorted(out.index) == [1, 2, 3, 4]
    assert out.at[1, "value"] == 1234.56      # PX_LAST      <- indice
    assert out.at[2, "value"] == 6.45         # YTM          <- tir
    assert out.at[3, "value"] == 5.31         # DURATION     <- duracion
    assert out.at[4, "value"] == 101.25       # PX_CLEAN_PCT <- precio
    assert (out["source"] == "lva").all() and (out["date"] == DAY).all()


def test_transform_null_and_empty():
    stg = pd.DataFrame([{"ticker": "LKPGBA0", "date": DAY, "indice": 10.0,
                         "tir": None, "duracion": float("nan"), "precio": None}])
    out = transform(stg, SERIES)
    assert list(out["series_id"]) == [1]
    empty = transform(pd.DataFrame(), SERIES)
    assert empty.empty and list(empty.columns) == FACT_COLUMNS
