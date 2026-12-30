# tests/analytics/benchmark/test_index_calendar.py
# ---------------------------------------------------------------
# The index calendar: a benchmark has a level on the days the unit
# value has a close - Monday to Friday, except 1 January and 25
# December - and on no other. No DB.
#
# Pinned down:
#   - which dates are index dates, and the close before / after one
#     that is not
#   - a price dated off the calendar is no row of its own: it is the
#     last known price on the next index date
#   - a rebalance that falls off the calendar is struck on the close
#     before it, and the levels are the ones carrying the prices to the
#     boundary gave
#   - a basket declared from a date off the calendar is struck on the
#     close before it when it can be priced there, on the next index
#     date when it cannot
# ---------------------------------------------------------------

import datetime as dt

import pytest

from src.pipelines.analytics.benchmark import index_calendar
from src.pipelines.analytics.benchmark.materialize import (
    chain, chain_levels, expand_fixed_weights, index_start, start_on_common_dates,
)

FRI, SAT, SUN, MON, TUE = (dt.date(2026, 10, 30), dt.date(2026, 10, 31), dt.date(2026, 11, 1),
                           dt.date(2026, 11, 2), dt.date(2026, 11, 3))


def _c(label, weight, prices):
    return {"label": label, "weight": weight, "prices": prices}


def test_weekdays_are_index_dates_except_new_year_and_christmas():
    assert [index_calendar.is_index_date(d) for d in (FRI, SAT, SUN, MON)] == [True, False, False, True]
    assert not index_calendar.is_index_date(dt.date(2026, 12, 25))     # a Friday
    assert not index_calendar.is_index_date(dt.date(2027, 1, 1))       # a Friday
    assert index_calendar.is_index_date(dt.date(2026, 12, 8))          # a holiday here, a close all the same
    assert index_calendar.on_or_before(SUN) == FRI and index_calendar.on_or_after(SAT) == MON
    assert index_calendar.on_or_before(MON) == index_calendar.on_or_after(MON) == MON
    # Friday 1 January 2027: the close before is Thursday 31 December.
    assert index_calendar.on_or_before(dt.date(2027, 1, 3)) == dt.date(2026, 12, 31)
    assert index_calendar.on_or_after(dt.date(2026, 12, 25)) == dt.date(2026, 12, 28)


def test_a_price_dated_on_a_saturday_opens_no_level():
    # A quotes its month end on the Saturday and not on the Monday; B
    # quotes on the index dates only.
    A = {FRI: 10.0, SAT: 11.0, TUE: 12.0}
    B = {FRI: 10.0, MON: 10.0, TUE: 10.0}
    period = {"from": FRI, "constituents": [_c("A", 0.5, A), _c("B", 0.5, B)]}

    free = dict(chain_levels([period]))
    assert free[SAT] == pytest.approx(105.0)                # without the calendar: a close on the Saturday

    levels = dict(chain_levels([period], calendar=True))
    assert sorted(levels) == [FRI, MON, TUE]
    assert levels[MON] == pytest.approx(105.0)              # the Saturday price, carried to the Monday
    assert levels[TUE] == pytest.approx(110.0)


def test_a_rebalance_on_a_sunday_is_struck_at_the_close_before():
    thu, dec1 = dt.date(2026, 10, 29), dt.date(2026, 12, 1)
    A = {thu: 10.0, FRI: 20.0, MON: 20.0, TUE: 20.0, dec1: 20.0}     # doubles, then flat
    B = {thu: 10.0, FRI: 10.0, MON: 10.0, TUE: 20.0, dec1: 20.0}     # flat, then doubles
    period = {"from": thu, "version_id": 7, "method": "fixed_weights",
              "rebalance_frequency": "monthly",
              "constituents": [_c("A", 0.5, A), _c("B", 0.5, B)]}

    free = expand_fixed_weights([period])
    assert [p["from"] for p in free] == [thu, SUN]               # 1 December is the last date: no strike
    on_calendar = expand_fixed_weights([period], calendar=True)
    assert [p["from"] for p in on_calendar] == [thu, FRI]

    before = dict(chain_levels(free))
    after = dict(chain_levels(on_calendar, calendar=True))
    assert SUN in before and SUN not in after and SAT not in after
    # The same index on the dates it keeps: 150 at Friday's close, 50/50
    # again from there, so B doubling adds 75.
    assert {d: before[d] for d in after} == pytest.approx(after)
    assert after[FRI] == pytest.approx(150.0) and after[TUE] == pytest.approx(225.0)
    # Friday's holdings are the re-struck ones (end of day).
    rows = {r["date"]: r for r in chain(on_calendar, calendar=True)}
    assert [h["weight"] for h in rows[FRI]["holdings"]] == pytest.approx([0.5, 0.5])


def test_a_boundary_that_lands_on_the_basket_start_strikes_nothing():
    A = {FRI: 10.0, MON: 11.0, TUE: 12.0}
    period = {"from": FRI, "method": "fixed_weights", "rebalance_frequency": "monthly",
              "constituents": [_c("A", 1.0, A)]}
    # 1 November is a Sunday: its close before is the Friday the basket starts on.
    assert [p["from"] for p in expand_fixed_weights([period], calendar=True)] == [FRI]


def test_a_daily_basket_is_re_struck_on_index_dates_only():
    A = {FRI: 10.0, SAT: 11.0, MON: 12.0, TUE: 12.0}
    B = {FRI: 10.0, MON: 10.0, TUE: 11.0}
    periods = expand_fixed_weights([{
        "from": FRI, "method": "fixed_weights", "rebalance_frequency": "daily",
        "constituents": [_c("A", 0.5, A), _c("B", 0.5, B)]}], calendar=True)
    assert [p["from"] for p in periods] == [FRI, MON]           # the last date strikes nothing


def test_a_basket_declared_off_the_calendar_starts_at_the_close_before():
    priced = [_c("A", 1.0, {FRI: 10.0, MON: 11.0})]
    assert index_start(SAT, priced) == FRI                      # declared from 31/10: base at Friday's close
    assert index_start(MON, priced) == MON
    # Its first price is the Saturday's: nothing to strike with on the Friday.
    assert index_start(SAT, [_c("A", 1.0, {SAT: 10.0, MON: 11.0})]) == MON

    moved = start_on_common_dates(
        [{"from": SAT, "version_id": 1, "constituents": priced}], calendar=True)
    assert [(p["from"], p["effective_from"]) for p in moved] == [(FRI, SAT)]
    levels = dict(chain_levels(moved, calendar=True))
    assert sorted(levels) == [FRI, MON] and levels[FRI] == pytest.approx(100.0)


def test_two_versions_that_land_on_one_close_leave_the_later_one():
    A = {FRI: 10.0, MON: 11.0}
    periods = [{"from": FRI, "version_id": 1, "constituents": [_c("A", 1.0, A)]},
               {"from": SAT, "version_id": 2, "constituents": [_c("A", 1.0, A)]}]
    assert [p["version_id"] for p in start_on_common_dates(periods, calendar=True)] == [2]


def test_the_sql_rule_names_the_same_days():
    sql = index_calendar.off_calendar_sql("p.date")
    assert "ISODOW FROM p.date) > 5" in sql
    for month, day in index_calendar.NO_CLOSE:
        assert f"MONTH FROM p.date) = {month} AND EXTRACT(DAY FROM p.date) = {day}" in sql
