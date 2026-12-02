# tests/prices/lva/test_backfill.py
# ---------------------------------------------------------------
# LVA backfill: the plan of a range and the order in which a backfill
# downloads and loads. No DB, no portal, no disk: the scraper, the
# loader and the "is this day on disk" question are replaced.
#
# What is being pinned down:
#   - a range asks for its weekdays only, never before the portal's
#     first date, and only for the days that are not on disk
#   - the missing days are scraped in sessions, and the stretch each
#     session covers is loaded before the next one starts - with the
#     days that were already on disk, each loaded once
#   - without a start it continues from the last date loaded, and a
#     feed never loaded refuses to guess one
#   - a session that brings nothing stops the backfill
#   - a dry run touches nothing
# ---------------------------------------------------------------

import datetime as dt

import pytest

from src.pipelines.prices.lva import run as lva

MON = dt.date(2026, 11, 2)                     # a Monday


def test_a_range_is_its_weekdays_split_by_what_is_on_disk():
    on_disk = {dt.date(2026, 11, 3), dt.date(2026, 11, 7)}          # the 7th is a Saturday
    plan = lva.plan_range(MON, dt.date(2026, 11, 10), lambda d: d in on_disk)
    assert plan["eligible"] == [dt.date(2026, 11, d) for d in (2, 3, 4, 5, 6, 9, 10)]
    assert plan["on_disk"] == [dt.date(2026, 11, 3)]
    assert plan["missing"] == [dt.date(2026, 11, d) for d in (2, 4, 5, 6, 9, 10)]


def test_a_range_never_starts_before_the_portal_does():
    plan = lva.plan_range(dt.date(2000, 1, 1), dt.date(2007, 8, 3), lambda d: False)
    assert plan["start"] == lva.DEFAULT_START
    assert plan["missing"] == [dt.date(2007, 8, d) for d in (1, 2, 3)]


def test_chunks_are_consecutive_stretches():
    days = list(range(7))
    assert lva.chunks(days, 3) == [[0, 1, 2], [3, 4, 5], [6]]
    assert lva.chunks([], 3) == []


@pytest.fixture
def portal(monkeypatch):
    """A portal that has every weekday but one holiday, and a disk."""
    import src.calendars.calendar_xlim as calendar
    import src.configs.machine_config as machine
    import src.scrapers.lva as scraper

    state = {"disk": set(), "holidays": set(), "calls": [], "loaded_through": None}

    class Path:
        def __init__(self, d):
            self.d = d

        def exists(self):
            return self.d in state["disk"]

    def download_range(start, end, timeout_seconds=10, pause_seconds=0.0):
        days = [d for d in lva.plan_range(start, end, lambda d: d in state["disk"])["missing"]]
        ok = [d for d in days if d not in state["holidays"]]
        state["disk"].update(ok)
        state["calls"].append(("download", start, end, pause_seconds))
        return {"succeeded": ok, "failed": [d for d in days if d in state["holidays"]], "skipped": []}

    def run_range(start, end):
        state["calls"].append(("load", start, end))
        return sorted(d for d in state["disk"] if start <= d <= end)

    monkeypatch.setattr(scraper, "daily_path", lambda d: Path(d))
    monkeypatch.setattr(scraper, "download_range", download_range)
    monkeypatch.setattr(machine, "assert_scraper", lambda: None)
    monkeypatch.setattr(calendar, "prev_business_day", lambda d: dt.date(2026, 11, 20))
    monkeypatch.setattr(lva, "run_range", run_range)
    monkeypatch.setattr(lva, "last_loaded_date", lambda: state["loaded_through"])
    return state


def test_a_backfill_downloads_in_sessions_and_loads_each_stretch_once(portal):
    portal["disk"] = {MON, dt.date(2026, 11, 12)}
    portal["holidays"] = {dt.date(2026, 11, 5)}
    out = lva.run_backfill(MON, dt.date(2026, 11, 13), chunk_days=4, pause_seconds=0.5)

    # Missing: 3,4,5,6 | 9,10,11,13 -> two sessions of four days.
    assert portal["calls"] == [
        ("download", dt.date(2026, 11, 3), dt.date(2026, 11, 6), 0.5),
        ("load", MON, dt.date(2026, 11, 6)),                     # from the range's start: the 2nd was on disk
        ("download", dt.date(2026, 11, 9), dt.date(2026, 11, 13), 0.5),
        ("load", dt.date(2026, 11, 7), dt.date(2026, 11, 13)),
    ]
    assert (out["eligible"], out["on_disk"], out["missing"]) == (10, 2, 8)
    assert out["failed"] == [dt.date(2026, 11, 5)]
    assert len(out["downloaded"]) == 7
    assert out["loaded"] == [dt.date(2026, 11, d) for d in (2, 3, 4, 6, 9, 10, 11, 12, 13)]


def test_a_backfill_continues_from_the_last_date_loaded(portal):
    portal["loaded_through"] = dt.date(2026, 11, 17)
    out = lva.run_backfill()
    assert (out["start"], out["end"]) == (dt.date(2026, 11, 18), dt.date(2026, 11, 20))
    assert [c[:3] for c in portal["calls"]] == [
        ("download", dt.date(2026, 11, 18), dt.date(2026, 11, 20)),
        ("load", dt.date(2026, 11, 18), dt.date(2026, 11, 20)),
    ]
    assert portal["calls"][0][3] == 1.0                          # a second between days by default

    portal["calls"].clear()
    portal["loaded_through"] = dt.date(2026, 11, 20)
    assert lva.run_backfill()["eligible"] == 0 and portal["calls"] == []


def test_a_feed_never_loaded_needs_a_start(portal):
    with pytest.raises(ValueError, match="give a start date"):
        lva.run_backfill()
    assert portal["calls"] == []


def test_days_on_disk_are_loaded_without_opening_the_browser(portal):
    portal["disk"] = {dt.date(2026, 11, d) for d in (16, 17, 18, 19, 20)}
    out = lva.run_backfill(dt.date(2026, 11, 16))
    assert portal["calls"] == [("load", dt.date(2026, 11, 16), dt.date(2026, 11, 20))]
    assert out["missing"] == 0 and len(out["loaded"]) == 5

    portal["calls"].clear()
    portal["disk"] = {dt.date(2026, 11, 16)}
    lva.run_backfill(dt.date(2026, 11, 16), download=False)
    assert portal["calls"] == [("load", dt.date(2026, 11, 16), dt.date(2026, 11, 20))]


def test_a_session_that_brings_nothing_stops_the_backfill(portal):
    portal["holidays"] = {dt.date(2026, 11, d) for d in range(2, 21)}     # a broken login looks like this
    with pytest.raises(RuntimeError, match="LVA_USER"):
        lva.run_backfill(MON, chunk_days=5)
    assert [c[0] for c in portal["calls"]] == ["download", "load"]        # stopped after the first session


def test_a_dry_run_touches_nothing(portal):
    out = lva.run_backfill(MON, dry_run=True, chunk_days=10)
    assert portal["calls"] == [] and out["dry_run"] is True
    assert (out["eligible"], out["missing"], out["loaded"]) == (15, 15, [])
