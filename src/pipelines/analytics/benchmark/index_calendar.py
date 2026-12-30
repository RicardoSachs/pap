# src/pipelines/analytics/benchmark/index_calendar.py
# ---------------------------------------------------------------
# The days a benchmark has a level on: the days the unit value has a
# close - Monday to Friday, except 1 January and 25 December.
#
# An index is read next to the fund it is assigned to, window by
# window, and a window's base is "the last close before the period".
# A level on a day the fund has none breaks that: a month-end price a
# vendor dates on a Saturday, or a rebalance on the 1st when the 1st is
# a Sunday, gave the index a close of its own after the fund's last
# one, and the index's fiscal year no longer started where the fund's
# did. So the index prints on the fund's calendar and on no other day.
# A price dated off the calendar is not lost: it is the last known
# price on the next index date, unless a newer one arrived by then.
#
# Pure: no database. OFF_CALENDAR_SQL says the same rule to PostgreSQL.
# ---------------------------------------------------------------

import datetime as dt

# (month, day) without a close although they may fall on a weekday.
NO_CLOSE = ((1, 1), (12, 25))


def is_index_date(day: dt.date) -> bool:
    return day.weekday() < 5 and (day.month, day.day) not in NO_CLOSE


def on_or_before(day: dt.date) -> dt.date:
    """The last index date at or before `day`."""
    while not is_index_date(day):
        day -= dt.timedelta(days=1)
    return day


def on_or_after(day: dt.date) -> dt.date:
    """The first index date at or after `day`."""
    while not is_index_date(day):
        day += dt.timedelta(days=1)
    return day


def off_calendar_sql(column: str) -> str:
    """A SQL condition true for the dates of `column` that are not index
    dates. `column` is a column name written by the caller, never input."""
    fixed = " OR ".join(
        f"(EXTRACT(MONTH FROM {column}) = {m} AND EXTRACT(DAY FROM {column}) = {d})"
        for m, d in NO_CLOSE)
    return f"(EXTRACT(ISODOW FROM {column}) > 5 OR {fixed})"
