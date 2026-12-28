# src/pipelines/analytics/tracking_error/run.py
# ---------------------------------------------------------------
# Entry points of the ex-ante tracking error of a fund against a
# benchmark.
#
#   run()         one date, computed on demand, nothing stored
#   run_series()  the rolling history: for each date of a cadence, the
#                 weights OF THAT DATE against the covariance of the
#                 window ENDING on it; stored in fact_tracking_error
#   run_scheduled()  the scheduler job `tracking_error`: extends every
#                 stored history to a date (pending() is its gate)
#   load()        reads everything several dates need in ONE pass
#                 (weights per date, prices and FX for the whole span)
#   evaluate()    one date out of loaded inputs, optionally with weight
#                 changes on top (the what-if calculator of the Risk page)
#   compute()     pure: weights + prices -> TE. Tests drive it directly.
#
# The history recomputes the backfill (tiers, buckets, betas) per date
# from that date's window, so no date uses returns from its future.
#
# Method (docs/TRACKING_ERROR_INPUTS.md has the input runbook):
#   - daily log returns on the SBS reporting-day grid, window_days
#     observations, annualised x252
#   - every asset's return is in PEN: local return + the log return of
#     its FX leg. A PEN exposure ('CCY_PEN') has zero return.
#   - short histories are completed by the beta-scaled backfill
#     (model.backfill_short), then one covariance over the union of
#     portfolio and benchmark assets
#   - two decompositions of the same TE in `detail`: `contribution`
#     on active weights (benchmark legs are rows of their own) and
#     `contribution_vs_bench` on excess returns over the benchmark
#     (legs spread over the holdings), with the standalone TE of each
#     position; docs/TRACKING_ERROR_GROUPS.md section 2
#   - beta: the fund's ex-ante beta to the benchmark from the same
#     covariance (`beta_bench`, `beta_contribution` in `detail`), and
#     the split of TE into the beta bet (te_beta = |beta - 1| x
#     benchmark volatility) and the rest (te_residual)
#   - vol: the fund's absolute volatility sqrt(port' S port), with
#     `asset_vol`, `vol_standalone`, `vol_contribution` in `detail`;
#     bench_vol is the benchmark's. Unlike TE, it depends on the
#     reporting currency and stale prices do not cancel out of it.
#   - te_zero_vol repeats the calculation with every non-'full' asset
#     removed from the active weights: the gap to te is how much of
#     the answer rests on the backfill
#   - currency != PEN subtracts that currency's return from every
#     column. Active weights sum to about zero, so TE barely moves.
#
# FX_SHIFT_DAYS: rows to shift the SBS currency returns. The SBS
# tipo_cambio extract stamps the run date, not the file's FECHA; set
# -1 if the office check (runbook A3) shows the rate is a day late.
# ---------------------------------------------------------------

import logging
from datetime import date, timedelta

import numpy as np
import pandas as pd

from src.calendars import reporting_days_in_range
from src.db.connection import get_connection
from src.pipelines.analytics.tracking_error import data, model

logger = logging.getLogger(__name__)

FX_SHIFT_DAYS = 0
WINDOW_DAYS = 756
FREQUENCIES = ("daily", "weekly", "monthly")


def _returns(prices: pd.DataFrame, grid) -> pd.DataFrame:
    if prices.empty:
        return pd.DataFrame(index=pd.DatetimeIndex(grid)[1:])
    return model.daily_returns(prices, grid)


def compute(
    w_port: dict,
    w_bench: dict,
    asset_prices: pd.DataFrame,
    fx_prices: pd.DataFrame,
    asset_fx: dict,
    buckets: dict,
    grid,
    halflife_days: float | None = None,
    currency: str = data.BASE,
) -> dict:
    """
    Pure calculation. Weights are {asset key: weight}; asset_prices is
    date x asset key (local currency), fx_prices date x FX key (PEN per
    unit), asset_fx {asset key: FX key or None}. See data.py for keys.
    """
    base_key, report_key = data.ccy_key(data.BASE), data.ccy_key(currency)
    keys = set(w_port) | set(w_bench)
    if currency != data.BASE:
        keys.add(report_key)            # needed as a column to convert with
    keys = sorted(keys)
    local, fx = _returns(asset_prices, grid), _returns(fx_prices, grid)
    sbs = [c for c in fx.columns if c.startswith("CCY_")]
    fx[sbs] = fx[sbs].shift(FX_SHIFT_DAYS)

    nan = pd.Series(np.nan, index=local.index)
    columns, fx_missing = {}, set()
    for key in keys:
        if key == base_key:
            columns[key] = nan.fillna(0.0)
        elif key.startswith("CCY_"):
            columns[key] = fx[key] if key in fx else nan
            if key not in fx:
                fx_missing.add(key)
        elif key in local:
            leg = asset_fx.get(key)
            if leg and leg not in fx:
                fx_missing.add(leg)
            columns[key] = local[key] + fx[leg] if leg in fx else local[key]
        else:
            columns[key] = nan
    returns = pd.DataFrame(columns, index=local.index)

    filled, info = model.backfill_short(returns, buckets)
    if currency != data.BASE:
        if report_key in fx_missing:
            raise ValueError(f"No FX series for {currency}; cannot report in it.")
        filled = filled.sub(filled[report_key], axis=0)
    cov = model.covariance(filled, returns.isna(), info["s2"], halflife_days)

    port = pd.Series(w_port, dtype=float).reindex(keys).fillna(0.0)
    bench = pd.Series(w_bench, dtype=float).reindex(keys).fillna(0.0)
    active = port - bench
    te, contribution = model.tracking_error(active, cov)
    te_zero_vol, _ = model.tracking_error(active.where(info["tier"] == "full", 0.0), cov)

    versus, uncovered = model.versus_benchmark(port, bench, cov)
    betas, fund_beta, bench_vol = model.beta(port, bench, cov)
    te_beta = abs(fund_beta - 1) * bench_vol
    vols, vol = model.volatility(port, cov)
    detail = info.assign(w_port=port, w_bench=bench, active=active,
                         contribution=contribution).join(versus).join(betas).join(vols)
    return {
        "te": te,
        "te_zero_vol": te_zero_vol,
        # te^2 == te_beta^2 + te_residual^2 (model.beta)
        "beta": fund_beta,
        "bench_vol": bench_vol,
        # absolute volatility of the fund, in the reporting currency
        "vol": vol,
        "corr_bench": fund_beta * bench_vol / vol if vol > 0 else None,
        "te_beta": te_beta,
        "te_residual": float(np.sqrt(max(te ** 2 - te_beta ** 2, 0.0))),
        # contribution_vs_bench.sum() + this == te (model.versus_benchmark)
        "uncovered_vs_bench": uncovered,
        "n_days": len(returns),
        "detail": detail,
        # The intermediate inputs, for the --dump of the CLI.
        "returns": returns, "filled": filled, "cov": cov,
        "stale": [k for k in model.stale(returns) if k != base_key],
        "fx_missing": sorted(fx_missing),
    }


def _grid(as_of: date, window_days: int) -> list[date]:
    start = as_of - timedelta(days=int(window_days * 1.6) + 30)
    return reporting_days_in_range(start, as_of)[-(window_days + 1):]


def cadence(dates: list[date], freq: str) -> list[date]:
    """The last of `dates` (ascending) in each ISO week or month; all for daily."""
    if freq not in FREQUENCIES:
        raise ValueError(f"Unknown frequency {freq!r}; one of {', '.join(FREQUENCIES)}.")
    if freq == "daily":
        return list(dates)
    if freq == "weekly":
        period = lambda d: d.isocalendar()[:2]
    else:
        period = lambda d: (d.year, d.month)
    return sorted({period(d): d for d in dates}.values())


def _add(conn, inputs: dict, legs: dict, meta: dict) -> None:
    """Series, prices and labels of more assets into loaded inputs."""
    # A held entity keeps the series the holdings rule picked.
    series = {**legs, **data.select_series(conn, meta)}
    fx_ids = sorted({int(s["fx"][1:]) for s in series.values()
                     if s["fx"] and s["fx"].startswith("S")})
    px = data.prices(
        conn,
        [s["series_id"] for s in series.values() if s["adjusted"]],
        [s["series_id"] for s in series.values() if not s["adjusted"]] + fx_ids,
        inputs["start"], inputs["end"])
    assets = {k: px[s["series_id"]] for k, s in series.items()
              if s["series_id"] in px and k not in inputs["asset_prices"]}
    fx = {f"S{sid}": px[sid] for sid in fx_ids
          if sid in px and f"S{sid}" not in inputs["fx_prices"]}
    # concat, not column assignment: that would drop the dates the frame lacks.
    inputs["asset_prices"] = pd.concat([inputs["asset_prices"], pd.DataFrame(assets)], axis=1)
    inputs["fx_prices"] = pd.concat([inputs["fx_prices"], pd.DataFrame(fx)], axis=1)
    inputs["series"].update(series)
    inputs["meta"].update(meta)
    inputs["labels"].update(data.names(conn, [int(k) for k in set(series) | set(meta)]))


def load(conn, port: dict, bench: dict, dates: list[date],
         window_days: int = WINDOW_DAYS) -> dict:
    """
    Everything evaluate() needs for `dates`, read once: the weights of
    each date and one price / FX frame from the start of the earliest
    window to the last date. port / bench are data.portfolio_row rows.
    """
    weights, meta, legs = {}, {}, {}
    for d in dates:
        w_port, m = data.portfolio_weights(conn, port, d)
        w_bench, leg = data.benchmark_weights(conn, bench["portfolio_id"], d)
        weights[d] = (w_port, w_bench)
        meta.update(m)
        legs.update(leg)
    start = _grid(min(dates), window_days)[0] - timedelta(days=10)
    fx_prices, fx_sources = data.fx_mid(conn, start, max(dates))
    inputs = {
        "port": port, "bench": bench, "window_days": window_days,
        "start": start, "end": max(dates), "weights": weights,
        "asset_prices": pd.DataFrame(), "fx_prices": fx_prices, "fx_sources": fx_sources,
        "series": {}, "meta": {}, "labels": {},
    }
    _add(conn, inputs, legs, meta)
    return inputs


def add_assets(conn, inputs: dict, entity_ids: list[int]) -> None:
    """
    Makes securities the fund does not hold available to evaluate()
    (the calculator buys them): their meta, series and prices join the
    loaded inputs. Already-known entities are skipped.
    """
    new = [e for e in entity_ids
           if str(e) not in inputs["series"] and str(e) not in inputs["meta"]]
    if not new:
        return
    meta = data.security_meta(conn, new)
    missing = [e for e in new if str(e) not in meta]
    if missing:
        raise ValueError(f"Unknown entity_id: {', '.join(map(str, missing))}.")
    _add(conn, inputs, {}, meta)


def evaluate(
    inputs: dict,
    as_of: date,
    halflife_days: float | None = None,
    currency: str = data.BASE,
    deltas: dict | None = None,
) -> dict:
    """
    compute() for one date of loaded inputs, labelled. `deltas` is
    {asset key: weight change} added to the fund's weights of that date
    - a trade is two entries, the asset and whatever funds it.
    """
    w_port, w_bench = inputs["weights"][as_of]
    if deltas:
        w_port = dict(w_port)
        for key, delta in deltas.items():
            w_port[key] = w_port.get(key, 0.0) + float(delta)

    result = compute(
        w_port, w_bench, inputs["asset_prices"], inputs["fx_prices"],
        asset_fx={k: s["fx"] for k, s in inputs["series"].items()},
        buckets={k: f"{m['ind_clase']}_{m['currency']}" for k, m in inputs["meta"].items()},
        grid=_grid(as_of, inputs["window_days"]),
        halflife_days=halflife_days, currency=currency.upper())

    detail, labels = result["detail"], inputs["labels"]
    detail.insert(0, "name", [labels.get(k, {}).get("name", k) for k in detail.index])
    detail.insert(1, "procode", [labels.get(k, {}).get("procode", k) for k in detail.index])
    result.update(
        portfolio=inputs["port"]["procode"], benchmark=inputs["bench"]["procode"],
        as_of=as_of, currency=currency.upper(), fx_sources=inputs["fx_sources"],
        # Forward legs net to zero, so the portfolio sum is NAV coverage.
        w_port_sum=float(detail["w_port"].sum()),
        w_bench_sum=float(detail["w_bench"].sum()))
    return result


def run(
    portfolio: str,
    benchmark: str,
    as_of: date,
    window_days: int = WINDOW_DAYS,
    halflife_days: float | None = None,
    currency: str = data.BASE,
) -> dict:
    """
    Ex-ante tracking error of fund `portfolio` against `benchmark`
    (both dim_portfolio procodes) with the weights of `as_of`. Returns
    compute()'s dict plus labels, the weight sums, the FX sources and
    the price frames read.
    """
    with get_connection() as conn:
        port = data.portfolio_row(conn, portfolio, benchmark=False)
        bench = data.portfolio_row(conn, benchmark, benchmark=True)
        inputs = load(conn, port, bench, [as_of], window_days)

    result = evaluate(inputs, as_of, halflife_days, currency)
    result.update(asset_prices=inputs["asset_prices"], fx_prices=inputs["fx_prices"])
    logger.info(
        f"{portfolio} vs {benchmark} {as_of}: TE {result['te']:.4%} "
        f"(zero-vol short names {result['te_zero_vol']:.4%}), "
        f"{len(result['detail'])} assets, {result['n_days']} days")
    return result


def run_series(
    portfolio: str,
    benchmark: str,
    start: date,
    end: date,
    freq: str = "weekly",
    window_days: int = WINDOW_DAYS,
    halflife_days: float | None = None,
) -> list[dict]:
    """
    Rolling ex-ante tracking error over [start, end] at a cadence
    (daily | weekly | monthly: the last date of each period on which
    both the fund and the benchmark have holdings), upserted into
    fact_tracking_error. Returns the stored rows.
    """
    with get_connection() as conn:
        port = data.portfolio_row(conn, portfolio, benchmark=False)
        bench = data.portfolio_row(conn, benchmark, benchmark=True)
        dates = cadence(
            data.common_dates(conn, port, bench["portfolio_id"], start, end), freq)
        if not dates:
            raise ValueError(
                f"{portfolio} vs {benchmark}: no date in {start}..{end} has both "
                f"fund positions and materialized benchmark holdings.")
        logger.info(f"{portfolio} vs {benchmark}: {len(dates)} {freq} dates "
                    f"{dates[0]}..{dates[-1]}, reading inputs")
        inputs = load(conn, port, bench, dates, window_days)

    # ponytail: prices -> returns and the backfill are redone per date
    # (about a second each). Build the return matrix once and slice it
    # if a daily history over years becomes routine.
    rows = []
    for i, d in enumerate(dates, 1):
        res = evaluate(inputs, d, halflife_days)
        detail = res["detail"]
        gross = float(detail["active"].abs().sum())
        full = float(detail.loc[detail["tier"] == "full", "active"].abs().sum())
        rows.append({
            "portfolio_id": port["portfolio_id"],
            "benchmark_portfolio_id": bench["portfolio_id"],
            "date": d, "window_days": window_days, "halflife_days": halflife_days or 0,
            "te": res["te"], "te_zero_vol": res["te_zero_vol"], "beta": res["beta"],
            "vol": res["vol"], "vol_bench": res["bench_vol"],
            "coverage": full / gross if gross else None,
            "w_port_sum": res["w_port_sum"], "n_assets": len(detail),
        })
        if i % 10 == 0 or i == len(dates):
            logger.info(f"{i}/{len(dates)} {d}: TE {res['te']:.4%}")

    with get_connection() as conn:
        data.store_series(conn, rows)
    logger.info(f"{portfolio} vs {benchmark}: {len(rows)} rows stored in fact_tracking_error")
    return rows


# ---- Scheduled run (job `tracking_error`) --------------------------

def pending(as_of: date) -> list[dict]:
    """The stored histories that cannot reach `as_of` yet: the fund has
    no valuation or the benchmark no materialized holdings on that date.
    Empty when every history can be extended (or already holds it)."""
    with get_connection() as conn:
        return [h for h in data.histories(conn)
                if h["last"] < as_of
                and not data.common_dates(conn, h, h["benchmark_portfolio_id"], as_of, as_of)]


def run_scheduled(as_of: date) -> list[dict]:
    """
    Extends every stored history (data.histories) to `as_of`: the dates
    after its last one, DAILY, with the estimator it was stored with. A
    history kept weekly by hand becomes daily from its last point on.
    Each history is its own run_series; one that fails does not hold
    the others back, and the failures are raised together at the end.
    Returns one summary per history extended.
    """
    with get_connection() as conn:
        stored = [h for h in data.histories(conn) if h["last"] < as_of]
    if not stored:
        logger.info(f"No stored tracking error history behind {as_of}.")
        return []

    summaries, failures = [], []
    for h in stored:
        pair = f"{h['portfolio']} vs {h['benchmark']}"
        try:
            rows = run_series(
                h["portfolio"], h["benchmark"], h["last"] + timedelta(days=1), as_of,
                freq="daily", window_days=h["window_days"],
                halflife_days=float(h["halflife_days"]) or None)
        except Exception as exc:
            logger.error(f"{pair}: tracking error history failed: {exc}")
            failures.append((pair, exc))
            continue
        summaries.append({"portfolio": h["portfolio"], "benchmark": h["benchmark"],
                          "window_days": h["window_days"], "dates": len(rows),
                          "to": rows[-1]["date"], "te": rows[-1]["te"]})
    if failures:
        names = ", ".join(p for p, _ in failures)
        raise RuntimeError(
            f"{len(failures)} tracking error history(ies) failed: {names}") from failures[0][1]
    return summaries
