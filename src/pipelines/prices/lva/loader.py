# src/pipelines/prices/lva/loader.py
# ---------------------------------------------------------------
# Loads transformed LVA index rows into fact_prices.
# Same replace semantics as the SBS feeds: a restated value replaces
# the stored one, an identical one is left alone.
# ---------------------------------------------------------------

import logging

import pandas as pd

logger = logging.getLogger(__name__)


def load_facts(conn, df: pd.DataFrame) -> tuple[int, int]:
    """Row-by-row upsert. Returns (written, unchanged)."""
    if df.empty:
        return 0, 0
    loaded = skipped = 0
    for _, row in df.iterrows():
        cur = conn.execute(
            """
            INSERT INTO fact_prices (series_id, date, price, source)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (series_id, date) DO UPDATE
                SET price = EXCLUDED.price, source = EXCLUDED.source
                WHERE fact_prices.price IS DISTINCT FROM EXCLUDED.price
            """,
            (
                int(row["series_id"]),
                row["date"],
                float(row["value"]),
                row["source"],
            ),
        )
        if cur.rowcount > 0:
            loaded += 1
        else:
            skipped += 1
    logger.info(f"fact_prices (lva): {loaded} written, {skipped} unchanged.")
    return loaded, skipped
