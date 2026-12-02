# src/pipelines/prices/lva/extract.py
# ---------------------------------------------------------------
# Readers for the two LVA index sources, plus the staging loader.
# Acquisition (portal login, date picker) lives in src/scrapers/lva.py;
# this module turns the files it leaves on disk into the staging grain:
# one row per (ticker, date).
#
#   read_daily(run_date)   data/raw/lva/diarios/Indices_RF_PE_<yyyymmdd>.csv
#                          The scraper writes the portal's table as TEXT,
#                          so numbers are Peruvian-style ('1.234,56').
#                          The date is the file's (run_date); the Fecha
#                          column inside repeats it and is ignored.
#   read_history(path)     a SpreadsheetML export (.xls that is XML
#                          inside) of an index's history. Numbers are
#                          plain, the date is the Fecha column.
#
# Both rename LVA's headers through RAW_COLUMNS; a column a source does
# not carry (moneda in the daily table, spread in the history) is NULL.
# ---------------------------------------------------------------

import logging
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from src.scrapers.lva import daily_path
from src.shared.tabular import parse_number

logger = logging.getLogger(__name__)

RAW_COLUMNS = {
    "Fecha": "fecha",
    "Nombre": "nombre",
    "Ticker": "ticker",
    "Familia": "familia",
    "Quiebre": "quiebre",
    "Índice": "indice",
    "DTD": "retorno",
    "DTD (%)": "retorno",
    "Tir": "tir",
    "Cupón": "cupon",
    "Cupon": "cupon",
    "Monto": "monto",
    "Plazo": "plazo",
    "Duración": "duracion",
    "Emisiones": "emisiones",
    "Precio": "precio",
    "Spread": "spread",
    "Moneda": "moneda",
}

TEXT_COLS = ["ticker", "nombre", "familia", "quiebre", "moneda"]
NUMERIC_COLS = ["indice", "retorno", "tir", "cupon", "monto", "plazo",
                "duracion", "emisiones", "precio", "spread"]
STG_COLUMNS = TEXT_COLS + NUMERIC_COLS + ["channel", "date", "loaded_at"]

CHANNEL_DAILY = "daily_csv"
CHANNEL_HISTORY = "history_xml"

_SS = {"ss": "urn:schemas-microsoft-com:office:spreadsheet"}


def read_daily(run_date: date) -> pd.DataFrame:
    """Staging frame for one day, empty when the file is not on disk."""
    path = daily_path(run_date)
    if not path.exists():
        logger.warning(f"lva: no file for {run_date} ({path.name}).")
        return pd.DataFrame(columns=STG_COLUMNS)
    logger.info(f"Reading {path.name}")
    raw = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    df = _normalize(raw, comma_decimal=True)
    df["date"] = run_date
    return _finish(df, CHANNEL_DAILY)


def read_history(path: Path) -> pd.DataFrame:
    """Staging frame for one SpreadsheetML history export. Stdlib XML
    parser: the files are our own exports from the LVA portal, read from
    local disk by hand; do not point this at untrusted input."""
    logger.info(f"Reading {Path(path).name}")
    rows = [
        [None if (data := cell.find("ss:Data", _SS)) is None else data.text
         for cell in row.findall("ss:Cell", _SS)]
        for row in ET.parse(path).getroot().findall(".//ss:Row", _SS)
    ]
    if len(rows) < 2:
        return pd.DataFrame(columns=STG_COLUMNS)
    width = len(rows[0])
    raw = pd.DataFrame([r for r in rows[1:] if len(r) == width], columns=rows[0])
    if "Fecha" not in raw.columns:
        raise ValueError(f"{Path(path).name}: no 'Fecha' column, found {list(raw.columns)}.")
    df = _normalize(raw, comma_decimal=False)
    df["date"] = pd.to_datetime(raw.loc[df.index, "Fecha"], errors="coerce").dt.date
    df = df[df["date"].notna()]
    return _finish(df, CHANNEL_HISTORY)


def _normalize(raw: pd.DataFrame, comma_decimal: bool) -> pd.DataFrame:
    """LVA headers -> staging columns, numbers parsed, rows without a
    ticker dropped. Keeps the input index."""
    raw = raw.rename(columns=lambda c: RAW_COLUMNS.get(str(c).strip(), c))
    df = pd.DataFrame(index=raw.index)
    for col in TEXT_COLS:
        df[col] = raw[col].map(_text) if col in raw.columns else None
    for col in NUMERIC_COLS:
        df[col] = (
            raw[col].map(lambda v: _num(v, comma_decimal)).astype(object)
            if col in raw.columns else None
        )
    return df[df["ticker"].notna()]


def _finish(df: pd.DataFrame, channel: str) -> pd.DataFrame:
    df = df.copy()
    df["channel"] = channel
    df["loaded_at"] = datetime.now()
    logger.info(f"lva: {len(df)} rows extracted ({channel}).")
    return df[STG_COLUMNS]


def load_stg(conn, df: pd.DataFrame) -> int:
    """Replaces the dates the frame brings: one copy per date."""
    if df.empty:
        return 0
    conn.execute("DELETE FROM stg_prices_lva WHERE date = ANY(%s)",
                 (sorted(set(df["date"])),))
    for _, row in df.iterrows():
        conn.execute(
            """
            INSERT INTO stg_prices_lva (
                ticker, nombre, familia, quiebre, moneda,
                indice, retorno, tir, cupon, monto,
                plazo, duracion, emisiones, precio, spread,
                channel, date, loaded_at
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s
            )
            """,
            tuple(
                int(v) if col == "emisiones" and v is not None else v
                for col in STG_COLUMNS
                for v in [_none(row[col])]
            ),
        )
    logger.info(f"stg_prices_lva: {len(df)} rows staged.")
    return len(df)


def _num(val, comma_decimal: bool) -> float | None:
    if isinstance(val, str):
        val = val.replace("%", "")
    return parse_number(val, comma_decimal=comma_decimal)


def _text(val) -> str | None:
    """Stripped string, or None for blanks and NaN."""
    if val is None or (isinstance(val, float) and val != val):
        return None
    s = str(val).strip()
    return s or None


def _none(val):
    """NaN/NaT -> None so psycopg writes NULL."""
    return None if val is None or pd.isna(val) else val
