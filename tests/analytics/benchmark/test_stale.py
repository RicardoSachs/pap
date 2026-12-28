# tests/analytics/benchmark/test_stale.py
# ---------------------------------------------------------------
# Which constituents hold the benchmarks back: the pure half of
# run.stale_constituents and the per-source expected date. No DB.
# ---------------------------------------------------------------

import datetime as dt

from src.pipelines.analytics.benchmark.run import expected_date, stale_legs

D = dt.date(2026, 12, 18)


def test_stale_legs_reports_a_behind_or_empty_series_once():
    legs = [
        {"benchmark": "B1", "label": "SPX", "series_id": 1, "source": "bloomberg"},
        {"benchmark": "B1", "label": "LVA SOB", "series_id": 2, "source": "lva"},
        {"benchmark": "B2", "label": "LVA SOB", "series_id": 2, "source": "lva"},
        {"benchmark": "B2", "label": "PEN FX", "series_id": 3, "source": "sbs"},
    ]
    last = {1: D, 2: D - dt.timedelta(days=1)}          # 3 never loaded
    out = stale_legs(legs, last, lambda source: D)
    assert [(s["benchmark"], s["series_id"], s["last"]) for s in out] == [
        ("B1", 2, D - dt.timedelta(days=1)), ("B2", 3, None)]
    assert stale_legs(legs, {1: D, 2: D, 3: D}, lambda source: D) == []


def test_expected_date_follows_each_source_calendar():
    monday = dt.date(2026, 12, 21)
    friday, thursday = dt.date(2026, 12, 18), dt.date(2026, 12, 17)
    assert expected_date("bloomberg", monday) == friday
    assert expected_date("lva", monday) == friday
    assert expected_date("sbs", monday) == friday
    assert expected_date("sbs_spp", monday) == thursday      # t-2
    # Thanksgiving 2026-11-26: NYSE closed, Lima open. On the Friday,
    # Bloomberg is still expected at Wednesday, LVA and SBS at Thursday.
    after = dt.date(2026, 11, 27)
    assert expected_date("bloomberg", after) == dt.date(2026, 11, 25)
    assert expected_date("lva", after) == dt.date(2026, 11, 26)
    assert expected_date("sbs", after) == dt.date(2026, 11, 26)
