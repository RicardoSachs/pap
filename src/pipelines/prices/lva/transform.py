# src/pipelines/prices/lva/transform.py
# ---------------------------------------------------------------
# Pure transform: stg_prices_lva rows -> fact_prices rows. No DB access.
#
# Entity and series mapping (one entity per index, four series each):
#   procode  LVA_<ticker>          entity_type 'index'   source 'lva'
#   PX_LAST       <- indice        index level
#   YTM           <- tir
#   DURATION      <- duracion
#   PX_CLEAN_PCT  <- precio
# The field names are the SBS rf_local ones on purpose, so a consumer
# queries one vocabulary across vendors.
#
# Only tickers with a registered series produce rows: LVA publishes
# every index it calculates and the universe wanted here is the short
# list in config/pipelines.yaml. A staged ticker without a series is
# the normal case, not a warning.
# ---------------------------------------------------------------

import logging

import pandas as pd

logger = logging.getLogger(__name__)

SOURCE_LVA = "lva"

# staging column -> series_registry field
FACT_FIELD_MAP = {
    "indice": "PX_LAST",
    "tir": "YTM",
    "duracion": "DURATION",
    "precio": "PX_CLEAN_PCT",
}

FACT_COLUMNS = ["series_id", "date", "value", "source"]


def procode(ticker: str) -> str:
    return f"LVA_{ticker}"


def transform(stg_df: pd.DataFrame, series: list[dict]) -> pd.DataFrame:
    """
    Maps staging rows to fact rows [series_id, date, value, source].
    `series`: series_registry rows carrying procode, field, series_id.
    A NULL figure produces no row.
    """
    if stg_df.empty:
        return pd.DataFrame(columns=FACT_COLUMNS)

    series_map = {(s["procode"], s["field"]): s["series_id"] for s in series}

    fact_rows = []
    for _, row in stg_df.iterrows():
        code = procode(row["ticker"])
        for stg_col, field in FACT_FIELD_MAP.items():
            sid = series_map.get((code, field))
            val = row.get(stg_col)
            if sid is None or val is None or pd.isna(val):
                continue
            fact_rows.append({
                "series_id": sid,
                "date": row["date"],
                "value": float(val),
                "source": SOURCE_LVA,
            })

    facts_df = pd.DataFrame(fact_rows, columns=FACT_COLUMNS)
    logger.info(f"lva transform: {len(facts_df)} fact rows.")
    return facts_df
