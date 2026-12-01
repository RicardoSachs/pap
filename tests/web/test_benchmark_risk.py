# tests/web/test_benchmark_risk.py
# ---------------------------------------------------------------
# The risk figures of the Benchmarks panel: realized volatility of the
# index, and the house fund's tracking error and information ratio
# against it, from two level series. No database needed.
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
