# tests/analytics/tracking_error/test_model.py
# ---------------------------------------------------------------
# Tests for the pure half of the tracking error. No DB.
#
# Pinned down:
#   - with complete data a' S a IS the variance of the simulated
#     active return series (the identity the whole measure rests on)
#   - a 2-asset case computed by hand; zero active weights give 0
#   - contributions sum to TE
#   - versus benchmark: asset TE is the sd of the simulated excess
#     return, contributions + uncovered = TE with weights that do
#     not sum to 1, contribution = sign * standalone * correlation
#   - beta: the OLS slope of the simulated fund return on the
#     benchmark's, contributions sum to it, and TE^2 = beta bet^2 +
#     residual variance
#   - volatility: the sd of the simulated fund return; contributions
#     sum to it
#   - backfill: real days untouched, filled days = beta * bucket,
#     beta recovered, diagonal term = s2 * n_filled / n_total
#   - proxy tier: beta 1 and the bucket's median residual variance
#   - prices forward-fill a bounded number of grid days
#   - run.compute end to end: FX legs on securities, cash and
#     forwards reproduce the hand-built PEN active series, and the
#     reporting currency drops out when active weights sum to zero
# ---------------------------------------------------------------

import numpy as np
import pandas as pd
import pytest

from src.pipelines.analytics.tracking_error.model import (
    TRADING_DAYS, backfill_short, beta, covariance, daily_returns, tracking_error,
    versus_benchmark, volatility,
)


def _returns(n_days=756, n_assets=5, seed=0):
    rng = np.random.default_rng(seed)
    return pd.DataFrame(rng.normal(0, 0.01, (n_days, n_assets)),
                        columns=[f"A{i}" for i in range(n_assets)])


def _no_fill(r):
    return r.isna(), pd.Series(0.0, index=r.columns)


def test_quadratic_form_is_variance_of_active_series():
    r = _returns()
    a = pd.Series([0.3, -0.1, 0.05, -0.2, -0.05], index=r.columns)
    te, contrib = tracking_error(a, covariance(r, *_no_fill(r)))
    assert te ** 2 == pytest.approx((r @ a).var() * TRADING_DAYS, rel=1e-12)
    assert contrib.sum() == pytest.approx(te, rel=1e-12)


def test_two_assets_by_hand():
    cov = pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["x", "y"], columns=["x", "y"])
    te, _ = tracking_error(pd.Series({"x": 0.5, "y": -0.5}), cov)
    # 0.25*0.04 + 0.25*0.09 - 2*0.25*0.01 = 0.0275
    assert te == pytest.approx(np.sqrt(0.0275))


def test_zero_active_weights():
    r = _returns()
    te, contrib = tracking_error(pd.Series(0.0, index=r.columns), covariance(r, *_no_fill(r)))
    assert te == 0.0 and (contrib == 0).all()


def test_beta_scaled_backfill():
    rng = np.random.default_rng(1)
    n, n_real, beta, sd = 756, 200, 1.5, 0.004
    peers = pd.DataFrame(rng.normal(0, 0.01, (n, 4)), columns=list("abcd"))
    bucket_r = peers.mean(axis=1)
    new = beta * bucket_r + rng.normal(0, sd, n)
    new.iloc[: n - n_real] = np.nan
    r = peers.assign(new=new)

    filled, info = backfill_short(r, {c: "eq_USD" for c in r.columns})

    assert info.loc["new", "tier"] == "short"
    assert info.loc["new", "n_filled"] == n - n_real
    assert info.loc["new", "beta"] == pytest.approx(beta, abs=0.2)
    assert info.loc["new", "s2"] == pytest.approx(sd ** 2, rel=0.3)
    b = info.loc["new", "beta"]
    np.testing.assert_array_equal(filled["new"].iloc[n - n_real:], new.iloc[n - n_real:])
    np.testing.assert_allclose(filled["new"].iloc[: n - n_real], b * bucket_r.iloc[: n - n_real])
    pd.testing.assert_frame_equal(filled[list("abcd")], peers)
    assert not filled.isna().any().any()

    cov = covariance(filled, r.isna(), info["s2"])
    plain = filled["new"].var() * TRADING_DAYS
    added = info.loc["new", "s2"] * (n - n_real) / n * TRADING_DAYS
    assert cov.loc["new", "new"] == pytest.approx(plain + added, rel=1e-12)
    assert cov.loc["a", "a"] == pytest.approx(peers["a"].var() * TRADING_DAYS, rel=1e-12)
    assert np.linalg.eigvalsh(cov.to_numpy()).min() > -1e-12


def test_proxy_and_uncovered_tiers():
    rng = np.random.default_rng(2)
    n = 756
    peers = pd.DataFrame(rng.normal(0, 0.01, (n, 3)), columns=list("abc"))
    short = 0.8 * peers.mean(axis=1) + rng.normal(0, 0.003, n)
    short.iloc[:600] = np.nan                       # 156 obs -> regression
    tiny = pd.Series(rng.normal(0, 0.01, n))
    tiny.iloc[:746] = np.nan                        # 10 obs -> proxy
    r = peers.assign(short=short, tiny=tiny, orphan=tiny)
    buckets = {c: "eq_USD" for c in ["a", "b", "c", "short", "tiny"]}   # orphan: none

    filled, info = backfill_short(r, buckets)

    assert info.loc["tiny", "tier"] == "proxy" and info.loc["tiny", "beta"] == 1.0
    regressed = info.loc[["a", "b", "c", "short"], "s2"]
    assert info.loc["tiny", "s2"] == pytest.approx(regressed.median())
    np.testing.assert_allclose(filled["tiny"].iloc[:746], peers.mean(axis=1).iloc[:746])
    assert info.loc["orphan", "tier"] == "uncovered" and info.loc["orphan", "s2"] == 0.0
    assert (filled["orphan"].iloc[:746] == 0).all()


def test_daily_returns_grid_and_bounded_ffill():
    days = pd.bdate_range("2026-01-05", periods=10)
    px = pd.DataFrame({"x": 100 * 1.01 ** np.arange(10.0), "gap": 50.0}, index=days)
    px.loc[days[2], "x"] = np.nan                   # one missing print: carried
    px.loc[days[4:9], "gap"] = np.nan               # five missing: beyond the limit
    r = daily_returns(px, days, ffill_limit=3)
    assert len(r) == 9
    assert r["x"].iloc[1] == 0.0                    # carried price -> zero return
    assert r["x"].iloc[2] == pytest.approx(2 * np.log(1.01))   # catch-up
    assert r["gap"].iloc[3:6].eq(0).all() and r["gap"].iloc[6:].isna().all()


def test_compute_end_to_end_currency_legs():
    # Fund: a PEN stock, a USD stock, USD cash, and a forward selling
    # USD. Benchmark: one PEN index. Checked against the simulated
    # active return series built by hand in PEN.
    from src.pipelines.analytics.tracking_error.run import compute

    rng = np.random.default_rng(3)
    days = pd.bdate_range("2023-01-02", periods=400)
    lvl = lambda sd: pd.Series(100 * np.exp(np.cumsum(rng.normal(0, sd, 400))), index=days)
    px = pd.DataFrame({"1": lvl(0.01), "2": lvl(0.012), "9": lvl(0.006)})
    fx = pd.DataFrame({"CCY_USD": lvl(0.004)})
    w_port = {"1": 0.5, "2": 0.3, "CCY_USD": 0.2 - 0.4, "CCY_PEN": 0.4}
    w_bench = {"9": 1.0}

    res = compute(w_port, w_bench, px, fx, {"1": None, "2": "CCY_USD", "9": None},
                  {"1": "146_PEN", "2": "146_USD"}, list(days))

    r = np.log(px).diff().iloc[1:]
    f = np.log(fx["CCY_USD"]).diff().iloc[1:]
    active = 0.5 * r["1"] + 0.3 * (r["2"] + f) - 0.2 * f - r["9"]
    assert res["te"] == pytest.approx(np.sqrt(active.var() * TRADING_DAYS), rel=1e-10)
    assert res["te_zero_vol"] == pytest.approx(res["te"])       # all on full history
    assert res["detail"]["contribution"].sum() == pytest.approx(res["te"])

    usd = compute(w_port, w_bench, px, fx, {"1": None, "2": "CCY_USD", "9": None},
                  {"1": "146_PEN", "2": "146_USD"}, list(days), currency="USD")
    # Active weights sum to zero here, so the reporting currency drops out.
    assert usd["te"] == pytest.approx(res["te"], rel=1e-10)
    # What --dump writes is enough to redo the number by hand.
    a = res["detail"]["active"]
    assert float(a @ res["cov"] @ a) == pytest.approx(res["te"] ** 2)
    assert res["filled"].shape == res["returns"].shape


def test_beta_is_the_regression_slope_and_splits_te():
    r = _returns()
    cov = r.cov() * TRADING_DAYS
    port = pd.Series([0.5, 0.3, -0.1, 0.2, 0.0], index=r.columns)     # sums to 0.9
    bench = pd.Series([0.0, 0.2, 0.0, 0.3, 0.5], index=r.columns)
    frame, fund_beta, bench_vol = beta(port, bench, cov)

    rb = r @ bench
    assert fund_beta == pytest.approx((r @ port).cov(rb) / rb.var())
    np.testing.assert_allclose(frame["beta_bench"], [r[c].cov(rb) / rb.var() for c in r.columns])
    assert frame["beta_contribution"].sum() == pytest.approx(fund_beta)
    assert bench_vol == pytest.approx(rb.std() * np.sqrt(TRADING_DAYS))
    assert beta(bench, bench, cov)[1] == pytest.approx(1)

    # TE^2 = beta bet^2 + variance of what the benchmark does not explain
    active = r @ (port - bench)
    residual = (active - (fund_beta - 1) * rb).var() * TRADING_DAYS
    te, _ = tracking_error(port - bench, cov)
    assert te ** 2 == pytest.approx(((fund_beta - 1) * bench_vol) ** 2 + residual)


def test_volatility_is_sd_of_fund_return():
    r = _returns()
    cov = r.cov() * TRADING_DAYS
    port = pd.Series([0.5, 0.3, -0.1, 0.2, 0.0], index=r.columns)
    frame, vol = volatility(port, cov)
    assert vol == pytest.approx((r @ port).std() * np.sqrt(TRADING_DAYS))
    assert frame["vol_contribution"].sum() == pytest.approx(vol)
    np.testing.assert_allclose(frame["asset_vol"], r.std() * np.sqrt(TRADING_DAYS))
    np.testing.assert_allclose(frame["vol_standalone"], port.abs() * frame["asset_vol"])


def test_versus_benchmark_decomposition():
    r = _returns()
    cov = r.cov() * TRADING_DAYS
    port = pd.Series([0.5, 0.3, -0.1, 0.2, 0.0], index=r.columns)     # sums to 0.9
    bench = pd.Series([0.0, 0.2, 0.0, 0.3, 0.5], index=r.columns)
    te, _ = tracking_error(port - bench, cov)
    frame, uncovered = versus_benchmark(port, bench, cov)

    alpha = r.sub(r @ bench, axis=0)                  # excess return of each asset
    np.testing.assert_allclose(frame["asset_te"], alpha.std() * np.sqrt(TRADING_DAYS))
    assert frame["contribution_vs_bench"].sum() + uncovered == pytest.approx(te)
    assert uncovered != pytest.approx(0)
    np.testing.assert_allclose(frame["contribution_vs_bench"],
                               np.sign(port) * frame["standalone"] * frame["corr"])
    active = r @ (port - bench)
    np.testing.assert_allclose(frame["corr"], [alpha[c].corr(active) for c in r.columns])
    assert frame.loc[r.columns[4], "contribution_vs_bench"] == 0      # benchmark-only leg

    # fully invested: nothing uncovered, the column alone sums to TE
    frame, uncovered = versus_benchmark(port / port.sum(), bench, cov)
    te, _ = tracking_error(port / port.sum() - bench, cov)
    assert uncovered == pytest.approx(0)
    assert frame["contribution_vs_bench"].sum() == pytest.approx(te)
