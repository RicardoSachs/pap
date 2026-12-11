# web/api/services/risk.py
# ---------------------------------------------------------------------------
# Risk service: the ex-ante tracking error of a fund against a benchmark,
# over src/pipelines/analytics/tracking_error. The analytics module owns the
# method; this module shapes its answer for the screen and keeps the loaded
# inputs between calls.
#
#   tracking_error()  one date: TE, per-asset rows, coverage flags. With
#                     `deltas` it is the what-if calculator: weight changes
#                     on top of the fund's weights, same covariance inputs.
#   series()          the stored rolling history (fact_tracking_error)
#   compute_series()  recomputes that history; launched in the shared
#                     background task by the route
#
# ONE-ENTRY CACHE, SINGLE PROCESS (same assumption as task_slot.py). Reading
# three years of prices for a few hundred series takes seconds; a what-if
# only changes weights. The loaded inputs of the LAST (fund, benchmark, date,
# window) are kept in this process's memory, so a recalculation costs the
# covariance only. A different fund, benchmark, date or window reloads. The
# inputs are read once per key: prices loaded after that are not seen until
# the key changes or the API restarts.
#
# The requested date snaps to the latest date on or before it on which both
# the fund has positions and the benchmark has materialized holdings; the
# response says which date that was.
# ---------------------------------------------------------------------------
from __future__ import annotations

import logging
import math
import threading
from datetime import date

from src.db.connection import get_connection
from src.pipelines.analytics.tracking_error import data as te_data
from src.pipelines.analytics.tracking_error import run as te

logger = logging.getLogger(__name__)

_lock = threading.RLock()
_cache: dict = {}


def _num(x) -> float | None:
    x = float(x)
    return None if math.isnan(x) or math.isinf(x) else x


def _fund(conn, portfolio_id: int) -> dict:
    cur = conn.cursor()
    cur.execute(
        "SELECT portfolio_id, procode, source, display_name FROM dim_portfolio "
        "WHERE portfolio_id = %s AND portfolio_type <> 'benchmark'", (portfolio_id,))
    row = cur.fetchone()
    if row is None:
        raise LookupError(f"No fund with portfolio_id {portfolio_id}.")
    return row


def _bench(conn, procode: str) -> dict:
    try:
        return te_data.portfolio_row(conn, procode, benchmark=True)
    except ValueError:
        raise LookupError(f"No benchmark named {procode}.") from None


def _loaded(portfolio_id: int, benchmark: str, as_of: date, window_days: int) -> dict:
    """The cached context of this key, loading it when the key changed."""
    key = (int(portfolio_id), benchmark, as_of, int(window_days))
    if _cache.get("key") == key:
        return _cache
    with get_connection() as conn:
        fund, bench = _fund(conn, portfolio_id), _bench(conn, benchmark)
        dates = te_data.common_dates(conn, fund, bench["portfolio_id"], None, as_of)
        if not dates:
            raise ValueError(
                f"No date on or before {as_of} has both positions of "
                f"{fund['procode']} and materialized holdings of {benchmark}.")
        snap = dates[-1]
        inputs = te.load(conn, fund, bench, [snap], window_days)
        cur = conn.cursor()
        cur.execute(
            "SELECT valor_cartera FROM fact_portfolio_valuation "
            "WHERE portfolio_id = %s AND date = %s AND source = %s",
            (fund["portfolio_id"], snap, fund["source"]))
        aum = cur.fetchone()
    _cache.clear()
    _cache.update(key=key, fund=fund, bench=bench, as_of=snap, inputs=inputs,
                  aum=float(aum["valor_cartera"]) if aum else None)
    logger.info(f"risk: loaded {fund['procode']} vs {benchmark} at {snap}")
    return _cache


def tracking_error(
    portfolio_id: int,
    benchmark: str,
    as_of: date,
    window_days: int = te.WINDOW_DAYS,
    halflife_days: float | None = None,
    deltas: dict[str, float] | None = None,
) -> dict:
    """
    TE and per-asset rows for one date. `deltas` ({asset key: weight
    change}; keys are entity ids as text or 'CCY_<code>') turns it into
    a what-if. Raises LookupError for an unknown fund or benchmark,
    ValueError for anything else the caller got wrong.
    """
    for key in deltas or {}:
        if not (key.isdigit() or key.startswith("CCY_")):
            raise ValueError(f"Not an asset key: {key!r}.")
    # One lock for load + evaluate: the calculation is about a second, and
    # serialising it keeps add_assets from racing a concurrent evaluate.
    with _lock:
        ctx = _loaded(portfolio_id, benchmark, as_of, window_days)
        if deltas:
            with get_connection() as conn:
                te.add_assets(conn, ctx["inputs"], [int(k) for k in deltas if k.isdigit()])
        res = te.evaluate(ctx["inputs"], ctx["as_of"], halflife_days, deltas=deltas)
        fund, bench, aum = ctx["fund"], ctx["bench"], ctx["aum"]

    detail, total = res["detail"], res["te"]
    rows = []
    for key, r in detail.iterrows():
        is_ccy = key.startswith("CCY_")
        if is_ccy:
            kind = "currency"
        elif r["w_port"] == 0 and r["w_bench"] != 0:
            kind = "benchmark"
        else:
            kind = "security"
        rows.append({
            "key": key,
            "name": f"{key[4:]} cash / FX" if is_ccy else r["name"],
            "procode": None if is_ccy else r["procode"],
            "kind": kind,
            "tier": r["tier"],
            "n_obs": int(r["n_obs"]),
            "n_filled": int(r["n_filled"]),
            "beta": _num(r["beta"]),
            "w_port": _num(r["w_port"]),
            "w_bench": _num(r["w_bench"]),
            "active": _num(r["active"]),
            "contribution": _num(r["contribution"]),
            "share": _num(r["contribution"] / total) if total else None,
            # the same TE on excess returns over the benchmark
            "asset_te": _num(r["asset_te"]),
            "standalone": _num(r["standalone"]),
            "corr": _num(r["corr"]),
            "contribution_bench": _num(r["contribution_vs_bench"]),
            "share_bench": _num(r["contribution_vs_bench"] / total) if total else None,
            # beta to the benchmark; "beta" above is the backfill's, to the bucket
            "beta_bench": _num(r["beta_bench"]),
            "beta_contribution": _num(r["beta_contribution"]),
            # absolute volatility of the fund
            "asset_vol": _num(r["asset_vol"]),
            "vol_standalone": _num(r["vol_standalone"]),
            "vol_contribution": _num(r["vol_contribution"]),
        })
    names = detail["name"]
    return {
        "portfolio": {"portfolio_id": fund["portfolio_id"], "procode": fund["procode"],
                      "display_name": fund["display_name"] or fund["procode"]},
        "benchmark": bench["procode"],
        "as_of": res["as_of"].isoformat(),
        "window_days": int(window_days),
        "halflife_days": halflife_days,
        "n_days": res["n_days"],
        "te": _num(total),
        "te_zero_vol": _num(res["te_zero_vol"]),
        # beta_contribution over the rows == beta; te^2 == te_beta^2 + te_residual^2
        "beta": _num(res["beta"]),
        "te_beta": _num(res["te_beta"]),
        "te_residual": _num(res["te_residual"]),
        # vol_contribution over the rows == vol
        "vol": _num(res["vol"]),
        "vol_bench": _num(res["bench_vol"]),
        "corr_bench": None if res["corr_bench"] is None else _num(res["corr_bench"]),
        # contribution_bench over the rows + this == te
        "uncovered_bench": _num(res["uncovered_vs_bench"]),
        "w_port_sum": _num(res["w_port_sum"]),
        "w_bench_sum": _num(res["w_bench_sum"]),
        "aum": aum,
        "rows": rows,
        "stale": [names[k] for k in res["stale"]],
        "fx_missing": res["fx_missing"],
        "fx_sources": res["fx_sources"],
    }


def series(
    portfolio_id: int,
    benchmark: str,
    window_days: int = te.WINDOW_DAYS,
    halflife_days: float | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[dict]:
    """The stored history of one pair and estimator, ascending."""
    with get_connection() as conn:
        fund, bench = _fund(conn, portfolio_id), _bench(conn, benchmark)
        rows = te_data.read_series(conn, fund["portfolio_id"], bench["portfolio_id"],
                                   window_days, halflife_days or 0, date_from, date_to)
    return [{"date": r["date"].isoformat(), "te": _num(r["te"]),
             "te_zero_vol": _num(r["te_zero_vol"]),
             **{f: None if r[f] is None else _num(r[f]) for f in ("beta", "vol", "vol_bench")},
             "coverage": None if r["coverage"] is None else _num(r["coverage"]),
             "n_assets": r["n_assets"]} for r in rows]


def fund_procode(portfolio_id: int, benchmark: str) -> str:
    """Validates the pair before a history task is launched; the fund's procode."""
    with get_connection() as conn:
        _bench(conn, benchmark)
        return _fund(conn, portfolio_id)["procode"]


def compute_series(**kwargs) -> dict:
    """run_series for the background task: a summary, not the rows."""
    rows = te.run_series(**kwargs)
    return {"dates": len(rows), "from": rows[0]["date"].isoformat(),
            "to": rows[-1]["date"].isoformat(), "last_te": rows[-1]["te"]}
