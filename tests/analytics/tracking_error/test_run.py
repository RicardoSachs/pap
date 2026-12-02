# tests/analytics/tracking_error/test_run.py
# ---------------------------------------------------------------
# Tests for the history and what-if plumbing of the tracking error
# run module. No DB: evaluate() is driven with hand-built inputs.
#
# Pinned down:
#   - cadence keeps the LAST available date of each week / month
#   - evaluate() uses the weights of the date asked for, and a later
#     price never moves an earlier date's number (no look-ahead)
#   - what-if deltas are weight changes on top of that date's fund
#     weights: selling the whole active bet into the benchmark leg's
#     funding brings TE to zero, and the stored weights are untouched
# ---------------------------------------------------------------

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from src.calendars import reporting_days_in_range
from src.pipelines.analytics.tracking_error.model import TRADING_DAYS
from src.pipelines.analytics.tracking_error.run import cadence, evaluate


def test_cadence_last_date_of_each_period():
    days = [dt.date(2026, 1, d) for d in (5, 6, 8, 12, 15, 16, 30)] + [dt.date(2026, 2, 3)]
    assert cadence(days, "daily") == days
    assert cadence(days, "weekly") == [
        dt.date(2026, 1, 8), dt.date(2026, 1, 16), dt.date(2026, 1, 30), dt.date(2026, 2, 3)]
    assert cadence(days, "monthly") == [dt.date(2026, 1, 30), dt.date(2026, 2, 3)]
    with pytest.raises(ValueError):
        cadence(days, "yearly")


def _inputs(window_days=120):
    grid = reporting_days_in_range(dt.date(2025, 1, 1), dt.date(2026, 3, 31))
    rng = np.random.default_rng(7)
    lvl = lambda sd: 100 * np.exp(np.cumsum(rng.normal(0, sd, len(grid))))
    prices = pd.DataFrame({"1": lvl(0.010), "2": lvl(0.015), "9": lvl(0.006)}, index=grid)
    d1, d2 = grid[-40], grid[-1]
    return {
        "port": {"procode": "FUND"}, "bench": {"procode": "BENCH"},
        "window_days": window_days,
        "weights": {
            d1: ({"1": 0.6, "CCY_PEN": 0.4}, {"9": 1.0}),
            d2: ({"1": 0.2, "2": 0.5, "CCY_PEN": 0.3}, {"9": 1.0}),
        },
        "asset_prices": prices, "fx_prices": pd.DataFrame(), "fx_sources": {},
        "series": {k: {"fx": None} for k in ("1", "2", "9")},
        "meta": {"1": {"ind_clase": 146, "currency": "PEN"},
                 "2": {"ind_clase": 146, "currency": "PEN"}},
        "labels": {"1": {"name": "ONE PE Equity", "procode": "SBS_1"}},
    }, grid, d1, d2


def _by_hand(prices, grid, as_of, window_days, weights):
    days = [d for d in grid if d <= as_of][-(window_days + 1):]
    r = np.log(prices.loc[days]).diff().iloc[1:]
    active = sum(w * r[k] for k, w in weights.items())
    return np.sqrt(active.var() * TRADING_DAYS)


def test_evaluate_each_date_uses_its_own_weights_and_window():
    inputs, grid, d1, d2 = _inputs()
    px = inputs["asset_prices"]

    early = evaluate(inputs, d1)
    late = evaluate(inputs, d2)
    assert early["te"] == pytest.approx(
        _by_hand(px, grid, d1, 120, {"1": 0.6, "9": -1.0}), rel=1e-10)
    assert late["te"] == pytest.approx(
        _by_hand(px, grid, d2, 120, {"1": 0.2, "2": 0.5, "9": -1.0}), rel=1e-10)
    assert early["detail"].loc["1", "name"] == "ONE PE Equity"
    assert early["detail"].loc["9", "name"] == "9"          # no label: the key

    # No look-ahead: prices after d1 do not move d1's number.
    inputs["asset_prices"] = px.copy()
    inputs["asset_prices"].loc[inputs["asset_prices"].index > d1] *= 3.0
    assert evaluate(inputs, d1)["te"] == pytest.approx(early["te"], rel=1e-12)


def test_what_if_deltas():
    inputs, grid, d1, _ = _inputs()
    base = evaluate(inputs, d1)

    # Sell asset 1, buy the benchmark leg: the fund becomes the benchmark.
    flat = evaluate(inputs, d1, deltas={"1": -0.6, "CCY_PEN": -0.4, "9": 1.0})
    assert flat["te"] == pytest.approx(0.0, abs=1e-12)
    assert flat["detail"].loc["9", "active"] == pytest.approx(0.0)

    # Buy 10% of a name the fund did not hold, funded from PEN cash.
    trade = evaluate(inputs, d1, deltas={"2": 0.10, "CCY_PEN": -0.10})
    assert trade["te"] == pytest.approx(
        _by_hand(inputs["asset_prices"], grid, d1, 120, {"1": 0.6, "2": 0.1, "9": -1.0}),
        rel=1e-10)
    assert trade["detail"]["contribution"].sum() == pytest.approx(trade["te"])
    assert trade["w_port_sum"] == pytest.approx(base["w_port_sum"])

    # The loaded weights are not mutated by a what-if.
    assert inputs["weights"][d1][0] == {"1": 0.6, "CCY_PEN": 0.4}
    assert evaluate(inputs, d1)["te"] == pytest.approx(base["te"], rel=1e-12)
