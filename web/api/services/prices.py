
# web/api/services/prices.py
# ---------------------------------------------------------------------------
# Prices service : price history for one security, split by source. In the pgetl
# schema prices live in fact_prices keyed by series_id; series_registry resolves
# (entity_id, field, source). The price-viewer compares the PX_LAST series across
# sources for one entity.
#
# adjusted=True reads price_adjusted from vw_prices_adjusted (schema 49):
# back-adjusted for dividends and capital changes, AS OF TODAY, so its ratios
# are total returns and its level is not a market price. The series ids are
# resolved first because series_id is the only filter that is pushed into the
# view; a join on entity_id would compute it over every series.
# ---------------------------------------------------------------------------
from __future__ import annotations

import logging

from src.db.connection import get_connection

logger = logging.getLogger(__name__)

_ASSET_CLASS = """
    CASE WHEN eq.security_id IS NOT NULL THEN 'equity'
         WHEN bd.security_id IS NOT NULL THEN 'bond'
         WHEN fnd.security_id IS NOT NULL OR e.entity_type = 'fund' THEN 'fund'
         ELSE 'security' END
"""


def get_price_series(
    entity_id: int,
    date_from: str | None = None,
    date_to: str | None = None,
    sources: list[str] | None = None,
    adjusted: bool = False,
) -> dict:
    """Return {entity, series:[{source, points:[{date, price}]}]} for one security."""
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""SELECT e.entity_id,
                       COALESCE(s.security_name, s.name, e.name) AS display_name,
                       {_ASSET_CLASS} AS asset_class,
                       eq.sector AS sector,
                       s.ticker,
                       s.currency AS base_currency,
                       idi.id_value AS isin
                FROM dim_entity e
                LEFT JOIN dim_security        s   ON s.entity_id   = e.entity_id
                LEFT JOIN dim_security_equity eq  ON eq.security_id = s.security_id
                LEFT JOIN dim_security_fund   fnd ON fnd.security_id = s.security_id
                LEFT JOIN dim_security_bond   bd  ON bd.security_id = s.security_id
                LEFT JOIN vw_entity_identifier_current idi ON idi.entity_id = e.entity_id AND idi.id_type = 'isin'
                WHERE e.entity_id = %s""",
            (entity_id,),
        )
        entity_row = cur.fetchone()
        if entity_row is None:
            return {"entity": None, "series": []}
        entity = dict(entity_row)

        sql = """
            SELECT series_id, source FROM series_registry
            WHERE entity_id = %s AND domain = 'prices' AND field = 'PX_LAST'
        """
        params: list = [entity_id]
        if sources:
            placeholders = ",".join("%s" for _ in sources)
            sql += f" AND source IN ({placeholders})"
            params += sources
        cur.execute(sql, params)
        source_of = {r["series_id"]: r["source"] for r in cur.fetchall()}

        table, column = (("vw_prices_adjusted", "price_adjusted") if adjusted
                         else ("fact_prices", "price"))
        sql = f"SELECT series_id, date, {column} AS price FROM {table} WHERE series_id = ANY(%s)"
        params = [list(source_of)]
        if date_from:
            sql += " AND date >= %s::date"
            params.append(date_from)
        if date_to:
            sql += " AND date <= %s::date"
            params.append(date_to)
        sql += " ORDER BY date"

        cur.execute(sql, params)
        series: dict[str, list[dict]] = {}
        for row in cur.fetchall():
            series.setdefault(source_of[row["series_id"]], []).append(
                {"date": row["date"].isoformat(), "price": row["price"]}
            )

    return {
        "entity": entity,
        "series": [{"source": src, "points": series[src]} for src in sorted(series)],
    }

