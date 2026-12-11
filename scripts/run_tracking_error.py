# scripts/run_tracking_error.py
# ---------------------------------------------------------------
# CLI entry point for the ex-ante tracking error (Postgres only).
#
# Usage:
#   python scripts/run_tracking_error.py --portfolio FONDO2 --benchmark SPP_BENCH_F2 --date 2026-11-20
#   python scripts/run_tracking_error.py ... --currency USD
#   python scripts/run_tracking_error.py ... --halflife-days 126
#   python scripts/run_tracking_error.py ... --window-days 504 --top 30
#   python scripts/run_tracking_error.py ... --dump out/te_2026-11-20
#
#   # history: rolling ex-ante TE, stored in fact_tracking_error
#   python scripts/run_tracking_error.py --portfolio FONDO2 --benchmark SPP_BENCH_F2 \
#       --from 2025-01-01 --to 2026-11-20 --freq weekly --halflife-days 126
#
# --from/--to switches to the history: one TE per date of the cadence
# (daily | weekly | monthly), each with the weights of that date and
# the window ending on it, upserted into fact_tracking_error.
#
# --dump writes the inputs and intermediate matrices as CSV (prices,
# FX, returns before and after the backfill, covariance, per-asset
# detail) so the number can be recomputed by hand; see _dump.
#
# Prints the tracking error, the same number with the short-history
# names at zero volatility, coverage by tier, the largest contributors
# on active weights and versus the benchmark (excess returns: asset
# TE, standalone TE, correlation), the beta to the benchmark with its
# contributors and the TE split it implies, the fund's absolute
# volatility with its contributors, and every name that is not on full
# history. Nothing is stored.
# Inputs runbook: docs/TRACKING_ERROR_INPUTS.md.
# ---------------------------------------------------------------

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.pipelines.analytics.tracking_error.run import (
    FREQUENCIES, WINDOW_DAYS, run, run_series,
)
from src.shared.logging import setup_logging

logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Ex-ante tracking error of a fund against a benchmark.")
    parser.add_argument("--portfolio", required=True, help="fund procode (dim_portfolio)")
    parser.add_argument("--benchmark", required=True, help="benchmark procode (dim_portfolio)")
    parser.add_argument("--date", type=date.fromisoformat,
                        help="as-of date of the weights (YYYY-MM-DD)")
    parser.add_argument("--from", type=date.fromisoformat, dest="date_from",
                        help="history: first date (with --to)")
    parser.add_argument("--to", type=date.fromisoformat, dest="date_to",
                        help="history: last date")
    parser.add_argument("--freq", default="weekly", choices=FREQUENCIES,
                        help="history cadence (default weekly)")
    parser.add_argument("--window-days", type=int, default=WINDOW_DAYS, dest="window_days",
                        help=f"daily observations in the covariance (default {WINDOW_DAYS})")
    parser.add_argument("--halflife-days", type=float, default=None, dest="halflife_days",
                        help="EWMA half-life; default equal weights")
    parser.add_argument("--currency", default="PEN", help="reporting currency (default PEN)")
    parser.add_argument("--top", type=int, default=15, help="contributors to list (default 15)")
    parser.add_argument("--dump", metavar="DIR",
                        help="write the inputs and intermediate matrices as CSV into DIR")
    args = parser.parse_args()
    history = args.date_from is not None or args.date_to is not None
    if history and (args.date_from is None or args.date_to is None or args.date):
        parser.error("history needs both --from and --to, and no --date.")
    if not history and args.date is None:
        parser.error("give --date, or --from and --to for the history.")

    setup_logging("run_tracking_error")

    if history:
        rows = run_series(args.portfolio, args.benchmark, args.date_from, args.date_to,
                          freq=args.freq, window_days=args.window_days,
                          halflife_days=args.halflife_days)
        print(f"\n{args.portfolio} vs {args.benchmark} | {args.freq} | {len(rows)} dates stored")
        print(f"{'date':<12}{'TE':>9}{'zero-vol':>10}{'beta':>8}{'vol':>9}{'vol bench':>11}"
              f"{'coverage':>10}{'assets':>8}")
        for r in rows:
            coverage = "" if r["coverage"] is None else f"{r['coverage']:.1%}"
            print(f"{r['date']!s:<12}{r['te']:>9.3%}{r['te_zero_vol']:>10.3%}"
                  f"{r['beta']:>8.3f}{r['vol']:>9.3%}{r['vol_bench']:>11.3%}"
                  f"{coverage:>10}{r['n_assets']:>8}")
        return

    res = run(args.portfolio, args.benchmark, args.date,
              window_days=args.window_days, halflife_days=args.halflife_days,
              currency=args.currency)
    detail = res["detail"]

    print(f"\n{res['portfolio']} vs {res['benchmark']} | {res['as_of']} | "
          f"{res['currency']} | {res['n_days']} daily returns")
    print(f"Tracking error (annualised)       {res['te']:.4%}")
    print(f"  short-history names at zero vol {res['te_zero_vol']:.4%}")
    print(f"Beta to the benchmark             {res['beta']:.4f}")
    print(f"  TE from the beta bet {res['te_beta']:.4%}, residual {res['te_residual']:.4%} "
          f"(squares add to TE; benchmark volatility {res['bench_vol']:.4%})")
    corr = "n/a" if res["corr_bench"] is None else f"{res['corr_bench']:.3f}"
    print(f"Volatility ({res['currency']})                  {res['vol']:.4%} "
          f"(benchmark {res['bench_vol']:.4%}, correlation {corr})")
    print(f"Weight sums: portfolio {res['w_port_sum']:.4f}, benchmark {res['w_bench_sum']:.4f}")

    print("\nCoverage by tier")
    tiers = detail.groupby("tier").agg(
        assets=("active", "size"), w_port=("w_port", "sum"),
        abs_active=("active", lambda s: s.abs().sum()),
        contribution=("contribution", "sum"))
    print(tiers.to_string(float_format=lambda v: f"{v:.4f}"))

    cols = ["name", "w_port", "w_bench", "active", "tier", "n_obs", "beta", "contribution"]
    fmt = lambda v: f"{v:.4f}"
    top = detail.reindex(detail["contribution"].abs().sort_values(ascending=False).index)
    print(f"\nTop {args.top} contributors")
    print(top.head(args.top)[cols].to_string(index=False, float_format=fmt))

    # Same TE on excess returns over the benchmark: the benchmark legs are
    # spread over the holdings. contribution = sign(w) * standalone * corr.
    vs_cols = ["name", "w_port", "asset_te", "standalone", "corr", "contribution_vs_bench"]
    top = detail.reindex(detail["contribution_vs_bench"].abs().sort_values(ascending=False).index)
    print(f"\nTop {args.top} contributors versus benchmark")
    print(top.head(args.top)[vs_cols].to_string(index=False, float_format=fmt))
    print(f"Sum {detail['contribution_vs_bench'].sum():.4%} + uncovered NAV "
          f"{res['uncovered_vs_bench']:.4%} = TE {res['te']:.4%}")

    beta_cols = ["name", "w_port", "beta_bench", "beta_contribution"]
    top = detail.reindex(detail["beta_contribution"].abs().sort_values(ascending=False).index)
    print(f"\nTop {args.top} contributors to beta (sum = {detail['beta_contribution'].sum():.4f})")
    print(top.head(args.top)[beta_cols].to_string(index=False, float_format=fmt))

    vol_cols = ["name", "w_port", "asset_vol", "vol_standalone", "vol_contribution"]
    top = detail.reindex(detail["vol_contribution"].abs().sort_values(ascending=False).index)
    print(f"\nTop {args.top} contributors to volatility (sum = {detail['vol_contribution'].sum():.4%})")
    print(top.head(args.top)[vol_cols].to_string(index=False, float_format=fmt))

    partial = detail[(detail["tier"] != "full") & (detail["active"] != 0)]
    if not partial.empty:
        print(f"\nNot on full history ({len(partial)})")
        print(partial.sort_values("active", key=abs, ascending=False)[cols]
              .to_string(index=False, float_format=fmt))

    if res["stale"]:
        names = detail.loc[res["stale"]]
        print(f"\nStale prices, over half the daily returns are zero "
              f"({len(names)}, |active| {names['active'].abs().sum():.4f}):")
        print("  " + ", ".join(names["name"]))
    if res["fx_missing"]:
        print(f"\nno FX series for: {', '.join(res['fx_missing'])} "
              f"(exposure treated as having no currency risk)")
    print("\nFX sources: " + ", ".join(f"{c}={p}" for c, p in sorted(res["fx_sources"].items())))

    if args.dump:
        _dump(res, Path(args.dump))


def _dump(res: dict, out: Path) -> None:
    """
    Everything needed to redo the number by hand. Matrix columns are
    asset keys (entity_id, or CCY_<code>); detail.csv maps key -> name.
      detail.csv           weights, tier, n_obs, n_filled, beta, s2, contribution,
                           and versus benchmark: asset_te, standalone, corr,
                           contribution_vs_bench; beta to the benchmark:
                           beta_bench, beta_contribution (`beta` is the
                           backfill's, to the bucket); absolute volatility:
                           asset_vol, vol_standalone, vol_contribution
      prices.csv           local-currency prices read (PX_LAST back-adjusted)
      fx.csv               FX levels, PEN per unit
      returns_real.csv     daily log returns in PEN before the backfill (blank = missing)
      returns_filled.csv   after the backfill, in the reporting currency
      covariance.csv       annualised; TE = sqrt(active' * covariance * active)
    covariance = cov(returns_filled) * 252, plus on each diagonal
    s2 * n_filled / n_days * 252 (equal weights).
    """
    out.mkdir(parents=True, exist_ok=True)
    frames = {
        "detail": res["detail"].rename_axis("key"),
        "prices": res["asset_prices"].rename_axis("date"),
        "fx": res["fx_prices"].rename_axis("date"),
        "returns_real": res["returns"].rename_axis("date"),
        "returns_filled": res["filled"].rename_axis("date"),
        "covariance": res["cov"].rename_axis("key"),
    }
    for name, frame in frames.items():
        frame.to_csv(out / f"{name}.csv")
    print(f"\nDumped {', '.join(frames)} to {out}")


if __name__ == "__main__":
    main()
