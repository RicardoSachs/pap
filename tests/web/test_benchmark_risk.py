# tests/web/test_benchmark_risk.py
# ---------------------------------------------------------------
# The risk figures of the Benchmarks panel: realized volatility of the
# index, and the house fund's tracking error, information ratio and
# beta against it, from two level series. No database needed.
# ---------------------------------------------------------------

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from web.api.services.benchmarks import MIN_RISK_OBSERVATIONS, risk_metrics


def _levels(returns, start=dt.date(2026, 1, 1)):
    """Levels on consecutive days from daily log returns, base 100."""
    days = [start + dt.timedelta(days=i) for i in range(len(returns) + 1)]
    return pd.Series(100.0 * np.exp(np.concatenate([[0.0], np.cumsum(returns)])), index=days)


def test_volatility_annualizes_by_the_observations_the_window_has():
    r = np.tile([0.01, -0.01], 50)                       # 100 daily returns
    out = risk_metrics(_levels(r))
    per_year = 100 / (100 / 365.25)                      # one return per calendar day
    assert out["volatility"] == pytest.approx(np.std(r, ddof=1) * np.sqrt(per_year))
    assert out["observations"] == 100
    assert out["tracking_error"] is None and out["information_ratio"] is None


def test_a_fund_that_is_the_index_plus_a_constant_has_no_tracking_error():
    r = np.tile([0.01, -0.01], 50)
    out = risk_metrics(_levels(r), _levels(r + 0.0001))
    assert out["tracking_error"] == pytest.approx(0.0, abs=1e-9)
    assert out["active_return"] == pytest.approx(0.0001 * 365.25)


def test_information_ratio_is_active_return_over_tracking_error():
    rng = np.random.default_rng(7)
    r_b = rng.normal(0.0, 0.01, 250)
    active = rng.normal(0.0002, 0.002, 250)
    out = risk_metrics(_levels(r_b), _levels(r_b + active))
    per_year = 365.25
    te = np.std(active, ddof=1) * np.sqrt(per_year)
    assert out["tracking_error"] == pytest.approx(te)
    assert out["information_ratio"] == pytest.approx(np.mean(active) * per_year / te)
    assert out["fund_volatility"] == pytest.approx(np.std(r_b + active, ddof=1) * np.sqrt(per_year))


def test_beta_is_the_slope_of_the_funds_returns_on_the_indexs():
    rng = np.random.default_rng(13)
    r_b = rng.normal(0.0, 0.01, 250)
    noise = rng.normal(0.0, 0.002, 250)
    out = risk_metrics(_levels(r_b), _levels(0.8 * r_b + noise))
    assert out["beta"] == pytest.approx(np.cov(0.8 * r_b + noise, r_b, ddof=1)[0, 1] / np.var(r_b, ddof=1))
    # A fund that moves 1.3 times the index, and nothing else: beta 1.3.
    assert risk_metrics(_levels(r_b), _levels(1.3 * r_b))["beta"] == pytest.approx(1.3)
    # An index that does not move has no beta; nor does an index alone.
    assert risk_metrics(_levels(np.zeros(250)), _levels(r_b))["beta"] is None
    assert risk_metrics(_levels(r_b))["beta"] is None


def test_only_the_dates_both_series_quote_count():
    r = np.tile([0.01, -0.01], 50)
    bench, fund = _levels(r), _levels(r)
    fund = fund.iloc[::2]                                # the fund quotes every other day
    out = risk_metrics(bench, fund)
    assert out["observations"] == len(fund) - 1
    assert out["tracking_error"] == pytest.approx(0.0, abs=1e-9)


def test_a_window_too_short_gives_no_figure_rather_than_a_noisy_one():
    r = np.full(MIN_RISK_OBSERVATIONS - 1, 0.001)
    out = risk_metrics(_levels(r), _levels(r))
    assert out["volatility"] is None and out["tracking_error"] is None
    assert out["observations"] == MIN_RISK_OBSERVATIONS - 1


def test_the_windows_table_carries_tracking_error_in_every_multi_day_window(monkeypatch):
    from web.api.services import benchmarks as svc

    rng = np.random.default_rng(3)
    r_b = rng.normal(0.0, 0.01, 400)
    bench = _levels(r_b, dt.date(2025, 10, 1))
    fund = _levels(r_b + rng.normal(0.0, 0.002, 400), dt.date(2025, 10, 1))
    days = list(bench.index)
    monkeypatch.setattr(svc, "levels", lambda procode, a=None, b=None: pd.DataFrame(
        {"date": [d for d in days if a <= d <= b], "level": [bench[d] for d in days if a <= d <= b]}))
    monkeypatch.setattr(svc.spp, "_prices", lambda series, a=None, b=None: pd.DataFrame(
        {"series_id": 1, "date": [d for d in days if a <= d <= b],
         "price": [fund[d] for d in days if a <= d <= b]}))
    t = days[-1]
    ref = {"t": t, "t1": days[-2], "t5": days[-6], "year": dt.date(2025, 12, 31),
           "month": days[-11], "month1": days[-31], "month2": days[-32],
           "m3": t - dt.timedelta(days=91), "fy": t - dt.timedelta(days=5), "m12": None}
    keys = ["d0", "d5", "mtd", "m1", "m2", "m3", "ytd", "fy", "m12"]
    te, ir, beta = svc._risk_rows("X", [{"series_id": 1}], ref, keys)
    assert te["kind"] == "te" and ir["kind"] == "ir" and beta["kind"] == "beta"
    # YTD reads its base from the year's last close.
    assert te["values"]["ytd"] > 0 and te["values"]["m3"] > 0
    assert ir["values"]["ytd"] is not None

    # 5D: the five returns between t5 and t, annualized by the days they span.
    def expected(a, b):
        f = np.log(fund[(fund.index >= a) & (fund.index <= b)]).diff().iloc[1:]
        x = np.log(bench[(bench.index >= a) & (bench.index <= b)]).diff().iloc[1:]
        return float((f - x).std(ddof=1) * np.sqrt(len(x) / ((b - a).days / 365.25)))

    assert te["values"]["d5"] == pytest.approx(expected(days[-6], t))
    assert te["values"]["mtd"] == pytest.approx(expected(days[-11], t))
    # A closed month runs between its own two closes, not to the control date.
    assert te["values"]["m1"] == pytest.approx(expected(days[-31], days[-11]))
    assert ir["values"]["d5"] is not None

    # Beta: the same windows, the same returns.
    def slope(a, b):
        f = np.log(fund[(fund.index >= a) & (fund.index <= b)]).diff().iloc[1:]
        x = np.log(bench[(bench.index >= a) & (bench.index <= b)]).diff().iloc[1:]
        return float(f.cov(x) / x.var(ddof=1))

    assert beta["values"]["d5"] == pytest.approx(slope(days[-6], t))
    assert beta["values"]["m1"] == pytest.approx(slope(days[-31], days[-11]))
    assert beta["values"]["ytd"] == pytest.approx(slope(dt.date(2025, 12, 31), t))
    # One return (m2 here), a single-day column or a missing base: no figure.
    assert te["values"]["m2"] is None and te["values"]["d0"] is None
    assert te["values"]["m12"] is None
    assert beta["values"]["m2"] is None and beta["values"]["d0"] is None
    assert beta["values"]["m12"] is None


def test_a_window_one_series_does_not_cover_gets_no_figure(monkeypatch):
    from web.api.services import benchmarks as svc

    rng = np.random.default_rng(5)
    r_b = rng.normal(0.0, 0.01, 300)
    bench = _levels(r_b, dt.date(2026, 2, 1))                # the index is born here
    fund = _levels(rng.normal(0.0, 0.01, 800), dt.date(2024, 10, 1))
    monkeypatch.setattr(svc, "levels", lambda procode, a=None, b=None: pd.DataFrame(
        {"date": [d for d in bench.index if a <= d <= b],
         "level": [bench[d] for d in bench.index if a <= d <= b]}))
    monkeypatch.setattr(svc.spp, "_prices", lambda series, a=None, b=None: pd.DataFrame(
        {"series_id": 1, "date": [d for d in fund.index if a <= d <= b],
         "price": [fund[d] for d in fund.index if a <= d <= b]}))
    t = min(bench.index[-1], fund.index[-1])
    ref = {"t": t, "m3": t - dt.timedelta(days=91), "year": dt.date(2025, 12, 31),
           "m12": t - dt.timedelta(days=365), "a3": t - dt.timedelta(days=1096)}
    te, ir, beta = svc._risk_rows("X", [{"series_id": 1}], ref, ["m3", "ytd", "m12", "a3"])
    assert te["values"]["m3"] > 0 and ir["values"]["m3"] is not None
    assert beta["values"]["m3"] is not None
    # The index has no level by these bases (the fund lacks the 3Y one too).
    for k in ("ytd", "m12", "a3"):
        assert te["values"][k] is None and ir["values"][k] is None
        assert beta["values"][k] is None


def test_the_rolling_tracking_error_ends_on_the_figure_of_its_last_window():
    from web.api.services.benchmarks import rolling_tracking_error

    rng = np.random.default_rng(7)
    r_b = rng.normal(0.0, 0.01, 120)
    bench = _levels(r_b)
    fund = _levels(r_b + rng.normal(0.0, 0.003, 120))
    line = rolling_tracking_error(bench, fund, 30)
    days = list(bench.index)
    # 120 returns, windows of 30: one figure per date from the 30th return on.
    assert len(line) == 91 and line.index[0] == days[30] and line.index[-1] == days[-1]
    last = risk_metrics(bench[bench.index >= days[-31]], fund[fund.index >= days[-31]])
    assert line.iloc[-1] == pytest.approx(last["tracking_error"])
    mid = risk_metrics(bench[(bench.index >= days[20]) & (bench.index <= days[50])],
                       fund[(fund.index >= days[20]) & (fund.index <= days[50])])
    assert line[days[50]] == pytest.approx(mid["tracking_error"])


def test_the_rolling_tracking_error_needs_a_whole_window_on_common_dates():
    from web.api.services.benchmarks import rolling_tracking_error

    r = np.tile([0.01, -0.01], 20)
    bench = _levels(r)
    assert rolling_tracking_error(bench, _levels(r), 40).empty is False
    assert rolling_tracking_error(bench, _levels(r), 41).empty
    # The fund quotes every other day: 20 common returns only.
    assert rolling_tracking_error(bench, _levels(r).iloc[::2], 30).empty


def test_the_rolling_beta_ends_on_the_figure_of_its_last_window():
    from web.api.services.benchmarks import rolling_beta_series

    rng = np.random.default_rng(17)
    r_b = rng.normal(0.0, 0.01, 120)
    bench = _levels(r_b)
    fund = _levels(0.9 * r_b + rng.normal(0.0, 0.003, 120))
    line = rolling_beta_series(bench, fund, 30)
    days = list(bench.index)
    # The same dates as the rolling tracking error: one per window end.
    assert len(line) == 91 and line.index[0] == days[30] and line.index[-1] == days[-1]
    last = risk_metrics(bench[bench.index >= days[-31]], fund[fund.index >= days[-31]])
    assert line.iloc[-1] == pytest.approx(last["beta"])
    mid = risk_metrics(bench[(bench.index >= days[20]) & (bench.index <= days[50])],
                       fund[(fund.index >= days[20]) & (fund.index <= days[50])])
    assert line[days[50]] == pytest.approx(mid["beta"])
    # A fund that is the index scaled has that beta on every date.
    assert rolling_beta_series(bench, _levels(1.5 * r_b), 30).to_numpy() == pytest.approx(1.5)


def test_the_rolling_beta_needs_a_whole_window_and_an_index_that_moves():
    from web.api.services.benchmarks import rolling_beta_series

    r = np.tile([0.01, -0.01], 20)
    bench = _levels(r)
    assert rolling_beta_series(bench, _levels(r), 40).empty is False
    assert rolling_beta_series(bench, _levels(r), 41).empty
    assert rolling_beta_series(bench, _levels(r).iloc[::2], 30).empty
    # A flat index: no variance to divide by, no figure.
    assert rolling_beta_series(_levels(np.zeros(40)), _levels(r), 20).empty


def test_the_rolling_alpha_is_the_difference_of_the_two_window_returns():
    from web.api.services.benchmarks import rolling_alpha_series

    rng = np.random.default_rng(11)
    fund = _levels(rng.normal(0.0005, 0.01, 80))
    ref = _levels(rng.normal(0.0, 0.01, 80))
    line = rolling_alpha_series(fund, ref, 20)
    days = list(fund.index)
    assert len(line) == 61 and line.index[0] == days[20] and line.index[-1] == days[-1]
    expected = (fund[days[-1]] / fund[days[-21]] - 1) - (ref[days[-1]] / ref[days[-21]] - 1)
    assert line.iloc[-1] == pytest.approx(expected)
    # Same series on both sides: no alpha. Fewer common dates than the window: nothing.
    assert rolling_alpha_series(fund, fund, 20).abs().max() == pytest.approx(0.0, abs=1e-12)
    assert rolling_alpha_series(fund, ref.iloc[::5], 20).empty


def test_the_distribution_places_the_last_value_in_standard_deviations():
    from web.api.services.benchmarks import distribution

    values = pd.Series([0.0, 0.01, 0.02, 0.03, 0.04])
    out = distribution(values)
    assert out["count"] == 5 and out["mean"] == pytest.approx(0.02)
    assert out["std"] == pytest.approx(float(np.std(values, ddof=1)))
    assert out["z"] == pytest.approx((0.04 - 0.02) / out["std"])
    assert out["percentile"] == pytest.approx(1.0)
    assert distribution(pd.Series([0.01, 0.01]))["z"] is None       # no dispersion
    assert distribution(pd.Series(dtype=float))["last"] is None
