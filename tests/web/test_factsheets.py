# tests/web/test_factsheets.py
# ---------------------------------------------------------------
# Factsheets: the pure parts (periods, formats, rebasing, alpha), the
# catalog's own consistency, the template validation and the render's
# promise that one failing block never takes the sheet with it. The
# services the blocks call are replaced; no database.
# ---------------------------------------------------------------

import datetime as dt

import pytest

from web.api.services import factsheets as fs


def test_periods_start_at_the_prior_close_or_whole_months_back():
    control = dt.date(2026, 11, 26)
    assert fs.period_start("MTD", control) == dt.date(2026, 10, 31)
    assert fs.period_start("YTD", control) == dt.date(2025, 12, 31)
    assert fs.period_start("FY", control) == dt.date(2026, 10, 31)
    assert fs.period_start("FY", dt.date(2026, 10, 31)) == dt.date(2025, 10, 31)
    assert fs.period_start("3M", control) == dt.date(2026, 8, 26)
    assert fs.period_start("1Y", control) == dt.date(2025, 11, 26)
    with pytest.raises(fs.BlockError):
        fs.period_start("2W", control)
    for p in fs.PERIODS:
        assert fs.period_start(p, control) < control


def test_figures_are_formatted_as_the_tables_print_them():
    # Basis points are whole: a decimal is asked for, never the default.
    assert fs.fmt_return(0.00123, "bps") == "+12"
    assert fs.fmt_return(-0.00123, "bps") == "-12"
    assert fs.fmt_return(0.00123, "bps", 1) == "+12.3"
    assert fs.fmt_return(0.1234, "pct") == "+12.34%"
    assert fs.fmt_return(None, "pct") == "-"
    assert fs.fmt_return(0.00004, "bps") == "0" and fs.fmt_return(-0.00004, "bps") == "0"
    assert fs.fmt_pct(0.1345) == "13.45%" and fs.fmt_pct(-0.0515, signed=True) == "-5.15%"
    assert fs.fmt_ratio(1.2) == "+1.20" and fs.fmt_sigma(-1.372) == "-1.37σ"
    assert fs.fmt_date("2026-11-26") == "26/11/2026"
    assert fs.tone(0.00123) == "pos" and fs.tone(-0.5, 1, 2) == "neg"
    # Judged on the printed figure: 0.4 bps prints as 0 and takes no color.
    assert fs.tone(0.00004) is None and fs.tone(-0.00004) is None and fs.tone(None) is None


def test_lines_are_rebased_on_the_first_date_all_of_them_have():
    lines = [{"name": "A", "points": [["2026-01-02", 50.0], ["2026-01-05", 55.0], ["2026-01-06", 60.0]]},
             {"name": "B", "points": [["2026-01-05", 200.0], ["2026-01-06", 210.0]]},
             {"name": "empty", "points": []}]
    based = fs.rebase(lines)
    assert [s["name"] for s in based] == ["A", "B"]
    assert based[0]["points"] == [["2026-01-05", 100.0], ["2026-01-06", pytest.approx(60 / 55 * 100)]]
    assert based[1]["points"][0] == ["2026-01-05", 100.0]
    assert fs.rebase([]) == []


def test_cumulative_alpha_is_the_house_minus_each_line_in_basis_points():
    lines = [{"name": "HOUSE", "points": [["d1", 100.0], ["d2", 102.0]]},
             {"name": "OTHER", "points": [["d1", 10.0], ["d2", 10.1]]},
             {"name": "LATE", "points": [["d2", 5.0]]}]
    curves = fs.cumulative_alpha(lines[:2], "HOUSE")
    assert [c["name"] for c in curves] == ["OTHER"]
    assert curves[0]["points"][0] == ["d1", 0.0]
    assert curves[0]["points"][1][1] == pytest.approx(100.0)          # 2% - 1% = 100 bps
    # A line that starts later moves everyone's zero to its first date.
    assert fs.cumulative_alpha(lines, "HOUSE")[0]["points"] == [["d2", 0.0]]
    assert fs.cumulative_alpha(lines, "NOBODY") == []


def test_lines_are_labelled_by_short_names():
    assert [fs.short_afp(n) for n in ("HABITAT", "INTEGRA", "PRIMA", "PROFUTURO", "PROFUTURO F3")] == [
        "HAB", "INT", "PRI", "PRO", "PRO"]
    assert fs.short_benchmark(3) == "BMK3" and fs.short_benchmark(None) == "BMK"
    lines = [{"name": "HABITAT"}, {"name": "Index A", "benchmark": True}, {"name": "PROFUTURO"}]
    assert fs.short_names(lines, 2) == {"HABITAT": "HAB", "Index A": "BMK2", "PROFUTURO": "PRO"}
    # Two benchmarks of one fund in the same chart are told apart.
    two = fs.short_names(lines + [{"name": "Index B", "benchmark": True}], 2)
    assert (two["Index A"], two["Index B"]) == ("BMK2a", "BMK2b")


def test_the_catalog_is_consistent_and_covers_unit_value_benchmarks_and_risk():
    blocks = fs.catalog()
    assert {b["module"] for b in blocks} == {"SPP Unit Value", "Benchmarks", "Risk", "Text"}
    assert len({b["key"] for b in blocks}) == len(blocks)
    for b in blocks:
        assert "fn" not in b and b["title"] and b["description"]
        assert b["kind"] in ("table", "chart", "stats", "text", "heading")
        for p in b["params"]:
            assert p["type"] in ("period", "window", "months", "benchmark", "against", "text",
                                 "portfolio", "count", "choice")
            assert {"key", "label", "default"} <= set(p)
            if p["type"] == "choice":
                assert p["default"] in [value for value, _ in p["options"]]


def test_a_template_keeps_only_what_its_blocks_take():
    t = fs.validate_template({
        "name": "  Fund 2 monthly ", "team": " Equities ", "fund": 2,
        "blocks": [{"key": "bench.rolling_te", "title": " TE ",
                    "params": {"window": 40, "period": "1Y", "junk": 1, "benchmark": ""}},
                   {"key": "text.note", "params": {"text": "Our view."}}]})
    assert (t["name"], t["team"], t["fund"]) == ("Fund 2 monthly", "Equities", 2)
    assert t["blocks"][0] == {"key": "bench.rolling_te", "title": "TE",
                              "params": {"window": 40, "period": "1Y"},
                              "width": "full", "height": "normal"}
    assert t["blocks"][1]["params"] == {"text": "Our view."}
    assert t["settings"] == {"orientation": "portrait"}


def test_a_template_keeps_the_layout_of_each_block_and_of_the_sheet():
    t = fs.validate_template({
        "name": "A", "settings": {"orientation": "landscape", "junk": 1},
        "blocks": [{"key": "bench.rolling_alpha", "width": "two_thirds", "height": "tall"},
                   {"key": "text.note", "width": "third", "params": {"text": "x"}},
                   {"key": "text.heading", "width": "half"}]})
    assert [(b["width"], b["height"]) for b in t["blocks"]] == [
        ("two_thirds", "tall"), ("third", "normal"), ("full", "normal")]   # a heading spans the sheet
    assert t["settings"] == {"orientation": "landscape"}


def test_blocks_share_a_row_while_their_widths_fit_six_columns():
    def b(key, width, kind="chart"):
        return {"key": key, "width": width, "kind": kind}

    rows = fs.rows_of([b("a", "half"), b("b", "half"), b("c", "two_thirds"), b("d", "half"),
                       b("e", "third"), b("h", "third", "heading"), b("f", "third"),
                       b("g", "third"), b("i", "third"), b("j", "nonsense")])
    assert [[x["key"] for x in r] for r in rows] == [
        ["a", "b"], ["c"], ["d", "e"], ["h"], ["f", "g", "i"], ["j"]]
    assert fs.rows_of([]) == []


@pytest.mark.parametrize("payload, message", [
    ({"name": " "}, "needs a name"),
    ({"name": "x" * 121}, "too long"),
    ({"name": "A", "fund": "2"}, "fund type"),
    ({"name": "A", "fund": True}, "fund type"),
    ({"name": "A", "fund": 7}, "one of 0, 1, 2, 3"),          # not a fund of the registry
    ({"name": "A", "blocks": [{"key": "nope"}]}, "not in the catalog"),
    ({"name": "A", "blocks": [{"key": "text.note", "params": {"text": ["a"]}}]}, "plain value"),
    ({"name": "A", "blocks": [{"key": "text.note", "params": {"text": "x" * 4001}}]}, "too long"),
    ({"name": "A", "blocks": [{"key": "text.heading"}] * 41}, "at most"),
    ({"name": "A", "blocks": [{"key": "text.note", "width": "quarter"}]}, "not a width"),
    ({"name": "A", "blocks": [{"key": "spp.rank", "height": "huge"}]}, "not a height"),
    ({"name": "A", "settings": {"orientation": "diagonal"}}, "orientation"),
])
def test_a_bad_template_is_refused_naming_the_problem(payload, message):
    with pytest.raises(ValueError, match=message):
        fs.validate_template(payload)


WINDOWS = {
    "control": "2026-11-26",
    "return_columns": [["d0", "26/11", "bps"], ["ytd", "YTD", "pct"], ["level", "Unit value", "level"]],
    "absolute": [
        {"afp": "OTHER", "fund": 2, "values": {"d0": -0.0002, "ytd": 0.05}},
        {"afp": "HOUSE", "fund": 2, "values": {"d0": 0.0012, "ytd": 0.061}},
        {"afp": "Index", "fund": 2, "benchmark": True, "values": {"d0": None, "ytd": 0.04}},
        {"afp": "HOUSE", "fund": 3, "values": {"d0": 0.5, "ytd": 0.5}},
    ],
    "relative": [
        {"afp": "HOUSE", "fund": 2, "absolute": True, "values": {"d0": 0.0012, "ytd": 0.061}},
        {"afp": "OTHER", "fund": 2, "values": {"d0": 0.00144, "ytd": 0.011}},
        {"afp": "Index", "fund": 2, "benchmark": True, "values": {"d0": -0.00006, "ytd": 0.021}},
    ],
}


@pytest.fixture
def no_database(monkeypatch):
    monkeypatch.setattr(fs.spp, "house", lambda: "HOUSE")
    monkeypatch.setattr(fs.spp, "windows", lambda day, metric: WINDOWS)
    monkeypatch.setattr(fs.benchmarks, "list_benchmarks", lambda: [])


def test_the_render_formats_a_table_and_survives_the_blocks_that_fail(no_database):
    out = fs.render({"fund": 2, "blocks": [
        {"key": "spp.returns_absolute", "title": "Returns", "width": "half", "height": "tall"},
        {"key": "bench.windows"},                      # no benchmark for the fund
        {"key": "gone.block"},                         # not in the catalog
        {"key": "text.note", "params": {"text": ""}},  # nothing written
        {"key": "text.heading", "params": {"text": "Risk"}},
    ]})
    assert (out["fund"], out["control"], out["house"]) == (2, "2026-11-26", "HOUSE")
    table, missing, gone, empty, heading = out["blocks"]

    assert table["kind"] == "table" and table["title"] == "Returns"
    assert (table["width"], table["height"]) == ("half", "tall")
    assert (missing["width"], missing["height"]) == ("full", "normal")
    assert [c["label"] for c in table["columns"]] == ["", "26/11", "YTD"]     # no level column
    # The shade is of the MTD, YTD and FY columns, not of the house row.
    assert [c.get("shade", False) for c in table["columns"]] == [False, False, True]
    assert [r["cells"][0] for r in table["rows"]] == ["HOUSE", "Index", "OTHER", "Rank"]
    assert table["rows"][0] == {"cells": ["HOUSE", "+12", "+6.10%"],
                                "tones": [None, "pos", "pos"], "bold": True}
    assert table["rows"][1]["cells"][1] == "-"
    assert table["rows"][2]["cells"][1] == "-2" and table["rows"][2]["tones"][1] == "neg"

    assert missing["kind"] == "error" and "No benchmark" in missing["error"]
    assert missing["title"] == "Performance vs benchmark"
    assert gone["kind"] == "error" and "not in the catalog" in gone["error"]
    assert empty["kind"] == "error"
    assert heading == {"key": "text.heading", "title": "Section heading", "kind": "heading",
                       "text": "Risk", "width": "full", "height": "normal"}


def test_the_relative_table_can_leave_the_benchmarks_out(no_database):
    def relative(params):
        return fs.render({"fund": 2, "blocks": [
            {"key": "spp.returns_relative", "params": params}]})["blocks"][0]

    table = relative({})
    assert [r["cells"] for r in table["rows"]] == [
        ["HOUSE", "+12", "+6.10%"], ["vs Index", "-1", "+2.10%"], ["vs OTHER", "+14", "+1.10%"],
        ["Rank", "1", "1"]]
    assert relative({"benchmark_rows": "show"})["rows"] == table["rows"]

    hidden = relative({"benchmark_rows": "hide"})
    assert [r["cells"][0] for r in hidden["rows"]] == ["HOUSE", "vs OTHER", "Rank"]
    assert hidden["columns"] == table["columns"]

    bad = relative({"benchmark_rows": "maybe"})
    assert bad["kind"] == "error" and "Show or Hide" in bad["error"]
    # The template keeps the choice as the plain value it is.
    t = fs.validate_template({"name": "A", "blocks": [
        {"key": "spp.returns_relative", "params": {"benchmark_rows": "hide"}}]})
    assert t["blocks"][0]["params"] == {"benchmark_rows": "hide"}


def test_the_return_tables_close_with_the_houses_rank_among_the_afps(no_database, monkeypatch):
    # The index beats every AFP in YTD and has no daily print; a second
    # competitor beats the house on the day and has no YTD.
    absolute = [
        {"afp": "OTHER", "fund": 2, "values": {"d0": -0.0002, "ytd": 0.05}},
        {"afp": "THIRD", "fund": 2, "values": {"d0": 0.0030, "ytd": None}},
        {"afp": "HOUSE", "fund": 2, "values": {"d0": 0.0012, "ytd": 0.061}},
        {"afp": "Index", "fund": 2, "benchmark": True, "values": {"d0": None, "ytd": 0.07}},
        {"afp": "HOUSE", "fund": 3, "values": {"d0": None, "ytd": 0.5}},
        {"afp": "OTHER", "fund": 3, "values": {"d0": 0.1, "ytd": 0.6}},
    ]
    relative = [
        {"afp": "HOUSE", "fund": 2, "absolute": True, "values": {"d0": 0.0012, "ytd": 0.061}},
        {"afp": "OTHER", "fund": 2, "values": {"d0": 0.0014, "ytd": 0.011}},
        {"afp": "Index", "fund": 2, "benchmark": True, "values": {"d0": None, "ytd": -0.009}},
    ]
    monkeypatch.setattr(fs.spp, "windows", lambda day, metric: {
        **WINDOWS, "absolute": absolute, "relative": relative})

    def last(key, fund=2, **params):
        table = fs.render({"fund": fund, "blocks": [{"key": key, "params": params}]})["blocks"][0]
        return table, table["rows"][-1]

    table, rank = last("spp.returns_absolute")
    # The index sits right under the house and does not compete: first in
    # YTD although the index returned more.
    assert [r["cells"][0] for r in table["rows"]] == ["HOUSE", "Index", "OTHER", "THIRD", "Rank"]
    assert rank == {"cells": ["Rank", "2", "1"], "tones": [None, None, None], "muted": True}
    assert [r.get("muted", False) for r in table["rows"]] == [False, False, False, False, True]
    assert "HOUSE's place in each window among the AFPs" in table["note"]
    # The relative table ranks on the same returns, and the same with its
    # benchmark rows shown or hidden.
    shown, shown_rank = last("spp.returns_relative")
    assert [r["cells"][0] for r in shown["rows"]] == ["HOUSE", "vs Index", "vs OTHER", "Rank"]
    assert shown_rank["cells"] == ["Rank", "2", "1"]
    assert last("spp.returns_relative", benchmark_rows="hide")[1]["cells"] == ["Rank", "2", "1"]
    # A window the house has no return for has no rank.
    assert last("spp.returns_absolute", fund=3)[1]["cells"] == ["Rank", "-", "2"]


def test_the_composition_block_prints_the_basket_that_prices_the_control_date(no_database, monkeypatch):
    asked = []

    def version_on(procode, day):
        asked.append((procode, str(day)))
        return {"version_id": 4, "effective_from": dt.date(2026, 3, 1), "constituents": [
            {"label": "SPX", "procode": "SPX_IDX", "weight": 0.6, "fx_procode": "USDPEN",
             "fx_divisor_procode": None},
            {"label": "SOB", "procode": "LVA_SOB", "weight": 0.4, "fx_procode": None,
             "fx_divisor_procode": None}]}

    monkeypatch.setattr(fs.benchmarks, "list_benchmarks", lambda: [
        {"procode": "IDX", "display_name": "Index", "fund": 2, "points": 300}])
    monkeypatch.setattr(fs.benchmarks, "version_on", version_on)
    # The declared dates are not asked: a version declared before it has
    # data would be named while the earlier one still prices the index.
    monkeypatch.setattr(fs.benchmarks, "versions", lambda procode: pytest.fail("declared dates"))
    (table,) = fs.render({"fund": 2, "blocks": [{"key": "bench.composition"}]})["blocks"]
    assert asked == [("IDX", "2026-11-26")]
    assert "version 4" in table["subtitle"]
    assert [r["cells"] for r in table["rows"]] == [
        ["SPX", "SPX_IDX", "× USDPEN", "60.00%"], ["SOB", "LVA_SOB", "-", "40.00%"]]

    monkeypatch.setattr(fs.benchmarks, "version_on", lambda procode, day: None)
    (none,) = fs.render({"fund": 2, "blocks": [{"key": "bench.composition"}]})["blocks"]
    assert none["kind"] == "error" and "no version in force" in none["error"]


def test_a_period_starts_at_the_close_the_return_tables_use_as_base(no_database, monkeypatch):
    # 31/10/2026 is a Saturday: the fiscal year's base is the close of 30/10.
    monkeypatch.setattr(fs.spp, "windows", lambda day, metric: {
        **WINDOWS, "dates": {"fy": "2026-10-30", "year": "2025-12-31", "m3": None}})
    ctx = fs.Context(2)
    assert ctx.span({"period": "FY"})[0] == dt.date(2026, 10, 30)
    assert ctx.span({})[::2] == (dt.date(2025, 12, 31), "YTD")
    assert ctx.span({"period": "3M"})[0] == dt.date(2026, 8, 26)       # no base: whole months back
    assert ctx.span({"period": "1M"})[:2] == (dt.date(2026, 10, 26), dt.date(2026, 11, 26))


def test_an_unexpected_failure_in_one_block_is_contained(no_database, monkeypatch):
    def boom(day, months, metric):
        raise RuntimeError("database went away")

    monkeypatch.setattr(fs.spp, "positions", boom)
    out = fs.render({"fund": 2, "blocks": [{"key": "spp.rank"}, {"key": "spp.returns_absolute"}]})
    assert out["blocks"][0]["kind"] == "error" and "database went away" in out["blocks"][0]["error"]
    assert out["blocks"][1]["kind"] == "table"


def test_the_references_of_an_alpha_block_come_as_one_plain_value():
    assert fs.against_keys({}) == ["benchmark"]
    assert fs.against_keys({"against": "INTEGRA"}) == ["INTEGRA"]
    assert fs.against_keys({"against": "benchmark, HABITAT,,benchmark "}) == ["benchmark", "HABITAT"]
    assert fs.against_keys({"against": " , "}) == ["benchmark"]
    # Several references are still a plain value for the template.
    t = fs.validate_template({"name": "A", "blocks": [
        {"key": "bench.alpha_distribution", "params": {"against": "benchmark,HABITAT"}}]})
    assert t["blocks"][0]["params"] == {"against": "benchmark,HABITAT"}


@pytest.fixture
def one_benchmark(no_database, monkeypatch):
    """A benchmark assigned to Fund 2, and a rolling alpha per reference:
    PRIMA has no common history with the house."""
    monkeypatch.setattr(fs.spp, "windows", lambda day, metric: {
        **WINDOWS, "dates": {"year": "2025-12-31"}})
    monkeypatch.setattr(fs.benchmarks, "list_benchmarks", lambda: [
        {"procode": "IDX", "display_name": "Index", "fund": 2, "points": 300}])
    asked = []

    def rolling_alpha(procode, window, against, start, end):
        asked.append(against)
        if against not in ("benchmark", "HABITAT", "PRIMA"):
            raise ValueError(f"'{against}' is neither the benchmark nor an AFP with a Fund 2.")
        shift = {"benchmark": 0.0, "HABITAT": 0.01, "PRIMA": 0.0}[against]
        points = [] if against == "PRIMA" else [["2026-11-25", 0.01 + shift], ["2026-11-26", 0.02 + shift]]
        return {"fund": 2, "house": "HOUSE", "against": against, "points": points,
                "reference": "Index" if against == "benchmark" else f"{against} F2",
                "stats": {"count": len(points), "mean": 0.015 + shift, "std": 0.007,
                          "last": 0.02 + shift, "z": 0.71, "percentile": 1.0}}

    monkeypatch.setattr(fs.benchmarks, "rolling_alpha", rolling_alpha)
    return asked


def test_an_alpha_against_one_reference_carries_its_mean_and_deviations(one_benchmark):
    line, hist = fs.render({"fund": 2, "blocks": [
        {"key": "bench.rolling_alpha"}, {"key": "bench.alpha_distribution"}]})["blocks"]
    assert one_benchmark == ["benchmark", "benchmark"]
    assert [t["name"] for t in line["traces"]] == ["Alpha vs Index"]
    assert line["traces"][0]["benchmark"] is True and line["traces"][0]["house"] is True
    assert line["traces"][0]["short"] == "HOU vs BMK2" and line["traces"][0]["y"] == [1.0, 2.0]
    assert [r["label"] for r in line["rules"]] == ["-2σ", "-1σ", "mean", "+1σ", "+2σ"]
    assert [r["label"] for r in hist["rules"]][-1] == "now +0.71σ"
    assert hist["rules"][-1]["now"] and hist["rules"][-1]["benchmark"] is True
    assert hist["subtitle"].endswith("2 dates")


def test_an_alpha_against_several_references_draws_one_of_each(one_benchmark):
    params = {"against": "benchmark,HABITAT,PRIMA"}
    line, hist, text = fs.render({"fund": 2, "blocks": [
        {"key": "bench.rolling_alpha", "params": params},
        {"key": "bench.alpha_distribution", "params": params},
        {"key": "bench.alpha_insight", "params": params}]})["blocks"]

    # One line per reference with points, each in its reference's color.
    assert [t["name"] for t in line["traces"]] == ["Alpha vs Index", "Alpha vs HABITAT F2"]
    assert [t["short"] for t in line["traces"]] == ["vs BMK2", "vs HAB"]
    assert line["traces"][0]["benchmark"] is True and line["traces"][1]["color_of"] == "HABITAT"
    assert not any(t["house"] for t in line["traces"]) and line["rules"] == []
    assert line["subtitle"].startswith("HOUSE F2 vs Index, HABITAT F2")
    # The reference without common history is named, not drawn.
    assert "PRIMA F2" in line["note"]

    # One histogram per reference, and where each last figure stands.
    assert [t["type"] for t in hist["traces"]] == ["histogram", "histogram"]
    assert hist["traces"][1]["color_of"] == "HABITAT" and hist["traces"][1]["x"] == [2.0, 3.0]
    assert [(r["label"], r["row"]) for r in hist["rules"]] == [
        ("BMK2 now +0.71σ", 0), ("HAB now +0.71σ", 1)]
    assert all(r["now"] for r in hist["rules"]) and hist["rules"][1]["color_of"] == "HABITAT"

    assert text["text"].count("At 26/11/2026") == 2 and "against HABITAT F2 is +3.00%" in text["text"]


def test_an_alpha_block_names_a_reference_that_does_not_exist(one_benchmark):
    out = fs.render({"fund": 2, "blocks": [
        {"key": "bench.rolling_alpha", "params": {"against": "benchmark,NOBODY"}},
        {"key": "bench.rolling_alpha", "params": {"against": "PRIMA"}}]})["blocks"]
    assert out[0]["kind"] == "error" and "NOBODY" in out[0]["error"]
    assert out[1]["kind"] == "error" and "Not enough common history" in out[1]["error"]


def test_the_charts_by_afp_draw_the_benchmarks_that_cover_the_period(one_benchmark, monkeypatch):
    def series(fund, afps, metric, start, end, benchmarks=False):
        assert benchmarks is True               # the service leaves them out unless asked
        return {"series": [
            {"afp": "HOUSE", "points": [["2026-01-02", 10.0], ["2026-01-05", 10.2], ["2026-03-02", 10.4]]},
            {"afp": "OTHER", "points": [["2026-01-02", 20.0], ["2026-01-05", 20.2], ["2026-03-02", 20.4]]},
            # It also quotes a day the house does not: the line leaves from zero.
            {"afp": "Index", "benchmark": True,
             "points": [["2026-01-01", 90.0], ["2026-01-02", 100.0], ["2026-03-02", 103.0]]},
            {"afp": "Young", "benchmark": True, "points": [["2026-03-02", 50.0]]}]}

    monkeypatch.setattr(fs.spp, "series", series)
    chart, level = fs.render({"fund": 2, "blocks": [
        {"key": "spp.alpha_chart"}, {"key": "spp.unit_value_chart"}]})["blocks"]
    other, index = chart["traces"]
    # The young index does not cut the AFPs' history: it is named instead.
    assert (other["name"], other["x"][0]) == ("OTHER", "2026-01-02")
    assert other["y"] == pytest.approx([0.0, 100.0, 200.0])
    assert index["name"] == "Index" and index["benchmark"] is True and index["short"] == "BMK2"
    assert index["y"] == pytest.approx([0.0, 100.0])
    assert "Young" in chart["note"] and "Index" not in chart["note"]

    assert [(t["name"], t["x"][0], t["y"][0]) for t in level["traces"]] == [
        ("HOUSE", "2026-01-02", 100.0), ("OTHER", "2026-01-02", 100.0), ("Index", "2026-01-02", 100.0)]
    assert level["traces"][2]["y"][-1] == pytest.approx(103.0) and level["traces"][2]["dash"] == "dot"
    assert "Young" in level["note"]


def test_the_cumulative_alpha_block_is_the_fund_minus_its_benchmark(one_benchmark, monkeypatch):
    # The index lacks the 1st and the fund the 4th: neither date counts.
    monkeypatch.setattr(fs.benchmarks, "levels_points", lambda procode, start, end: {
        "points": [["2026-01-02", 200.0], ["2026-01-03", 202.0], ["2026-01-04", 300.0], ["2026-01-05", 198.0]]})
    monkeypatch.setattr(fs.spp, "series", lambda fund, afps, metric, start, end: {"series": [
        {"afp": "Index", "benchmark": True, "points": [["2026-01-02", 1.0]]},
        {"afp": "HOUSE", "points": [["2026-01-01", 9.0], ["2026-01-02", 10.0],
                                    ["2026-01-03", 10.2], ["2026-01-05", 10.1]]}]})
    chart, = fs.render({"fund": 2, "blocks": [{"key": "bench.alpha_chart"}]})["blocks"]
    line, = chart["traces"]
    assert line["x"] == ["2026-01-02", "2026-01-03", "2026-01-05"]
    assert line["y"] == pytest.approx([0.0, 100.0, 200.0])
    assert line["name"] == "HOUSE F2 vs Index" and line["short"] == "HOU vs BMK2"
    assert line["house"] is True and line["color_of"] == "HOUSE"
    assert chart["y_suffix"] == " bps" and chart["zero"] is True
    assert chart["subtitle"] == "HOUSE F2 minus Index · YTD · 02/01/2026 to 05/01/2026"


def test_the_cumulative_alpha_block_says_why_it_cannot_be_drawn(one_benchmark, monkeypatch):
    monkeypatch.setattr(fs.benchmarks, "levels_points", lambda procode, start, end: {
        "points": [["2026-01-02", 200.0]]})
    monkeypatch.setattr(fs.spp, "series", lambda *a: {"series": [
        {"afp": "HOUSE", "points": [["2026-01-03", 10.0]]}]})
    apart, = fs.render({"fund": 2, "blocks": [{"key": "bench.alpha_chart"}]})["blocks"]
    assert apart["kind"] == "error" and "no common dates" in apart["error"]
    monkeypatch.setattr(fs.benchmarks, "list_benchmarks", lambda: [
        {"procode": "FREE", "display_name": "Free", "fund": None, "points": 300}])
    free, = fs.render({"fund": 2, "blocks": [
        {"key": "bench.alpha_chart", "params": {"benchmark": "FREE"}}]})["blocks"]
    assert free["kind"] == "error" and "not assigned to a fund" in free["error"]


def test_the_rolling_beta_block_draws_every_afp_against_the_rule_at_one(one_benchmark, monkeypatch):
    monkeypatch.setattr(fs.benchmarks, "rolling_beta", lambda procode, window, start, end, method: {
        "fund": 2, "window": window, "house": "HOUSE", "series": [
            {"afp": "OTHER", "house": False, "points": [["2026-11-25", 0.9], ["2026-11-26", 0.95]]},
            {"afp": "HOUSE", "house": True, "points": [["2026-11-25", 1.02], ["2026-11-26", 1.04]]},
            {"afp": "LATE", "house": False, "points": []}]})
    chart, = fs.render({"fund": 2, "blocks": [
        {"key": "bench.rolling_beta", "params": {"window": 40}}]})["blocks"]
    assert chart["kind"] == "chart" and chart["title"] == "Ex-post beta history"
    assert [(t["name"], t["house"], t["short"]) for t in chart["traces"]] == [
        ("OTHER", False, "OTH"), ("HOUSE", True, "HOU")]
    assert chart["traces"][1]["y"] == [1.02, 1.04]              # a beta is not a percent
    assert "y_suffix" not in chart and chart["rules"][0]["at"] == 1.0
    assert chart["subtitle"] == "Fund 2 vs Index · 40-day window · YTD"


def test_the_rolling_blocks_take_exponential_weights(one_benchmark, monkeypatch):
    asked = []

    def rolling(procode, window, start, end, method):
        asked.append((window, method))
        return {"fund": 2, "house": "HOUSE", "series": [
            {"afp": "HOUSE", "house": True, "points": [["2026-11-26", 0.02]] if method == "ewma" else []}]}

    monkeypatch.setattr(fs.benchmarks, "rolling_te", rolling)
    monkeypatch.setattr(fs.benchmarks, "rolling_beta", rolling)
    te, beta, short, bad = fs.render({"fund": 2, "blocks": [
        # The window is not used, so a wrong one does not stop the block.
        {"key": "bench.rolling_te", "params": {"method": "ewma", "window": 1}},
        {"key": "bench.rolling_beta", "params": {"method": "ewma"}},
        {"key": "bench.rolling_te"},                     # a sheet saved before the choice existed
        {"key": "bench.rolling_te", "params": {"method": "other"}}]})["blocks"]
    assert asked == [(120, "ewma"), (120, "ewma"), (60, "equal")]
    assert te["subtitle"] == beta["subtitle"] == "Fund 2 vs Index · EWMA · λ 0.94 · YTD"
    assert "half-life" in te["note"] and "half-life" in beta["note"]
    assert short["kind"] == "error" and "window of 60 days" in short["error"]
    assert bad["kind"] == "error" and "not a weighting" in bad["error"]


def test_a_sheet_without_a_fund_is_refused():
    with pytest.raises(ValueError, match="fund"):
        fs.render({"blocks": []})


def test_a_sheet_for_a_fund_the_registry_does_not_declare_is_refused(no_database, monkeypatch):
    # The readers fall back to the first fund for one they do not know:
    # the sheet would print Fund 0 under a "Fund 7" heading.
    monkeypatch.setattr(fs.afps, "funds", lambda: [0, 2])
    with pytest.raises(ValueError, match="one of 0, 2"):
        fs.render({"fund": 7, "blocks": [{"key": "spp.returns_absolute"}]})
    with pytest.raises(ValueError, match="one of 0, 2"):
        fs.validate_template({"name": "A", "fund": 3})
    assert fs.render({"fund": 2, "blocks": []})["fund"] == 2
    assert fs.validate_template({"name": "A", "fund": 0})["fund"] == 0
    assert fs.validate_template({"name": "A"})["fund"] is None      # a template for any fund


# ---- Risk --------------------------------------------------------------------

FUNDS = [
    {"portfolio_id": 1, "procode": "FONDO3", "portfolio_type": "own_account", "display_name": "Fondo 3"},
    {"portfolio_id": 2, "procode": "FONDO13", "portfolio_type": "own_account", "display_name": None},
    {"portfolio_id": 3, "procode": "X", "portfolio_type": "own_account", "display_name": "Fondo 2"},
    {"portfolio_id": 4, "procode": "PEER3", "portfolio_type": "regulator_filing", "display_name": "Peer 3"},
    {"portfolio_id": 5, "procode": "IDX3", "portfolio_type": "benchmark", "display_name": "Index 3"},
]


def test_a_fund_type_finds_the_own_account_that_ends_in_its_number():
    assert [p["portfolio_id"] for p in fs.fund_portfolios(FUNDS, 3)] == [1]   # not FONDO13, not the peer
    assert [p["portfolio_id"] for p in fs.fund_portfolios(FUNDS, 2)] == [3]   # by its name
    assert fs.fund_portfolios(FUNDS, 0) == []


def _asset(key, name, **more):
    return {"key": key, "name": name, "kind": "security", "tier": "full", "w_port": 0.0,
            "w_bench": 0.0, "active": 0.0, "contribution": 0.0, "share": 0.0,
            "contribution_bench": 0.0, "share_bench": 0.0, "asset_te": 0.1, "standalone": 0.0,
            "corr": 0.5, "beta_bench": 1.0, "beta_contribution": 0.0, "asset_vol": 0.2,
            "vol_standalone": 0.0, "vol_contribution": 0.0, **more}


RISK = {
    "as_of": "2026-12-09", "n_days": 755, "te": 0.02, "te_zero_vol": 0.018, "beta": 0.9,
    "te_beta": 0.012, "te_residual": 0.016, "vol": 0.08, "vol_bench": 0.085, "corr_bench": 0.96,
    "uncovered_bench": 0.001, "w_port_sum": 0.97, "w_bench_sum": 1.0, "aum": 1e9,
    "stale": ["Old bond"], "fx_missing": [],
    "rows": [
        _asset("1", "Alpha", w_port=0.30, w_bench=0.20, active=0.10, contribution=0.012, share=0.6,
               contribution_bench=0.010, share_bench=0.5, beta_contribution=0.33, vol_contribution=0.03),
        _asset("2", "Beta", tier="short", w_port=0.10, w_bench=0.30, active=-0.20, contribution=-0.002,
               share=-0.1, contribution_bench=0.006, share_bench=0.3, beta_contribution=0.09,
               vol_contribution=0.01),
        _asset("CCY_USD", "USD cash / FX", kind="currency", w_port=0.57, w_bench=0.50, active=0.07,
               contribution=0.010, share=0.5, contribution_bench=0.003, share_bench=0.15,
               beta_contribution=0.48, vol_contribution=0.04),
    ],
}


def test_the_rows_of_a_risk_view_carry_its_own_contribution_largest_first():
    active = fs.risk_rows(RISK, "active")
    assert [r["name"] for r in active] == ["Alpha", "USD cash / FX", "Beta"]
    assert sum(r["contribution"] for r in active) == pytest.approx(RISK["te"])

    # Versus the benchmark the unseen NAV is a row, so the column still sums.
    bench = fs.risk_rows(RISK, "bench")
    assert bench[-1]["name"] == "Uncovered NAV" and bench[-1]["w_port"] == pytest.approx(0.03)
    assert sum(r["contribution"] for r in bench) == pytest.approx(RISK["te"])

    # Beta and volatility give no share: it is the contribution over the total.
    beta = fs.risk_rows(RISK, "beta")
    assert [r["name"] for r in beta] == ["USD cash / FX", "Alpha", "Beta"]
    assert sum(r["share"] for r in beta) == pytest.approx(1.0)
    assert fs.risk_coverage(RISK) == pytest.approx(0.17 / 0.37)


@pytest.fixture
def risk_desk(one_benchmark, monkeypatch):
    calls = []
    monkeypatch.setenv("TE_LIMITS_F3", "40,50")

    def tracking_error(portfolio_id, benchmark, as_of, halflife_days=None):
        calls.append((portfolio_id, benchmark, str(as_of), halflife_days))
        if portfolio_id == 3:
            raise ValueError("No date on or before 2026-12-10 has both positions and holdings.")
        return RISK

    monkeypatch.setattr(fs.benchmarks, "list_benchmarks", lambda: [
        {"procode": "IDX", "display_name": "Index", "fund": 3, "points": 300}])
    monkeypatch.setattr(fs.portfolios, "list_portfolios", lambda: FUNDS)
    monkeypatch.setattr(fs.risk, "tracking_error", tracking_error)
    return calls


def _render_risk(*blocks):
    return fs.render({"fund": 3, "blocks": list(blocks)})["blocks"]


def test_the_risk_blocks_of_one_sheet_share_one_reading_of_the_model(risk_desk):
    summary, bars, table = _render_risk(
        {"key": "risk.summary"}, {"key": "risk.contributors", "params": {"top": 2}},
        {"key": "risk.detail", "params": {"view": "bench", "top": 2}})
    assert len(risk_desk) == 1 and risk_desk[0][0] == 1 and risk_desk[0][3] is None

    assert summary["kind"] == "stats" and "Fondo 3 vs " in summary["subtitle"]
    assert "weights of 09/12/2026" in summary["subtitle"]
    values = {i["label"]: i["value"] for i in summary["items"]}
    assert values["Tracking error"] == "2.00%" and values["Beta"] == "0.90"
    assert values["Coverage"] == "45.9%" and values["NAV in model"] == "97.0%"
    assert "Stale prices" in summary["note"] and "Old bond" in summary["note"]

    bar = bars["traces"][0]
    assert bars["kind"] == "chart" and bar["type"] == "bar"
    assert bar["labels"] == ["Alpha", "USD cash / FX"]
    assert bar["values"] == pytest.approx([1.2, 1.0]) and bar["texts"] == ["1.200%", "1.000%"]
    assert "2 largest of 3 lines" in bars["note"]

    labels = [c["label"] for c in table["columns"]]
    assert labels[6:9] == ["Asset TE", "Standalone TE", "Corr"] and labels[-1] == "Share of TE"
    assert [r["cells"][0] for r in table["rows"]] == ["Alpha", "Beta", "Other (2 lines)", "Total"]
    assert table["rows"][2]["cells"][-2:] == ["0.400%", "20.0%"]      # 0.3% + 0.1% uncovered
    assert table["rows"][-1]["cells"][-2:] == ["2.000%", "100.0%"] and table["rows"][-1]["bold"]


def test_a_risk_view_in_beta_units_is_printed_as_plain_numbers(risk_desk):
    (bars,) = _render_risk({"key": "risk.contributors",
                            "params": {"view": "beta", "estimator": "63"}})
    assert risk_desk[0][3] == 63.0
    assert bars["x_suffix"] == "" and bars["traces"][0]["texts"][0] == "0.480"
    assert "total 0.900" in bars["subtitle"] and "half-life 63 days" in bars["subtitle"]


def test_a_risk_block_says_what_it_could_not_read(risk_desk):
    refused, unknown, gone = _render_risk(
        {"key": "risk.summary", "params": {"portfolio": 3}},
        {"key": "risk.summary", "params": {"estimator": "7"}},
        {"key": "risk.summary", "params": {"portfolio": 99}})
    assert refused["kind"] == "error" and "No date on or before" in refused["error"]
    assert "not a covariance" in unknown["error"]
    assert "does not exist any more" in gone["error"]


def test_a_sheet_whose_fund_has_no_account_asks_for_the_portfolio(risk_desk, monkeypatch):
    monkeypatch.setattr(fs.portfolios, "list_portfolios", lambda: FUNDS[1:])
    (block,) = _render_risk({"key": "risk.summary"})
    assert block["kind"] == "error" and "Choose the portfolio" in block["error"]


def test_the_risk_histories_draw_what_is_stored_and_say_what_is_not(risk_desk, monkeypatch):
    asked = []

    def series(portfolio_id, benchmark, halflife_days=None, date_from=None, date_to=None):
        asked.append((portfolio_id, benchmark, halflife_days))
        return [
            {"date": "2026-10-02", "te": 0.021, "te_zero_vol": 0.019, "beta": None, "vol": None, "vol_bench": None},
            {"date": "2026-10-09", "te": 0.020, "te_zero_vol": 0.018, "beta": 0.9, "vol": None, "vol_bench": None},
        ]

    monkeypatch.setattr(fs.risk, "series", series)
    te, beta, vol = _render_risk({"key": "risk.te_history"}, {"key": "risk.beta_history"},
                                 {"key": "risk.vol_history"})
    assert asked[0][0] == 1 and asked[0][2] is None
    assert [t["name"] for t in te["traces"]] == ["Tracking error"]       # no zero-volatility line
    assert te["traces"][0]["y"] == pytest.approx([2.1, 2.0])
    assert [r["at"] for r in te["rules"]] == [40.0, 50.0] and "Fund 3: 40% and 50%" in te["note"]
    assert beta["traces"][0]["x"] == ["2026-10-09"] and beta["rules"][0]["at"] == 1.0
    assert vol["kind"] == "error" and "not stored for these dates yet" in vol["error"]

    monkeypatch.setattr(fs.risk, "series", lambda *a, **k: [])
    (empty,) = _render_risk({"key": "risk.te_history"})
    assert empty["kind"] == "error" and "No stored history" in empty["error"]


def test_the_titles_follow_one_rule():
    titles = {b["key"]: b["title"] for b in fs.catalog()}
    assert len(set(titles.values())) == len(titles)
    for key, title in titles.items():
        if key.startswith("risk."):
            assert title.startswith("Ex-ante ")
        if key.startswith("spp."):
            assert title.endswith(" by AFP")
        if key.startswith(("bench.rolling_te", "bench.rolling_beta", "bench.risk")):
            assert title.startswith("Ex-post ")


def test_the_tracking_error_limits_of_each_fund_come_from_the_env(monkeypatch):
    monkeypatch.setenv("TE_LIMITS_F2", " 45.5, 30 ")
    monkeypatch.setenv("TE_LIMITS_F1", "20")
    monkeypatch.setenv("TE_LIMITS_F0", "")                       # as .env.example leaves it
    rules, said = fs.te_limits(2)
    assert [(r["axis"], r["at"], r["label"]) for r in rules] == [
        ("y", 30.0, "limit 30%"), ("y", 45.5, "limit 45.5%")]
    assert all(r["limit"] for r in rules) and said == "Tracking error limits of Fund 2: 30% and 45.5%."
    assert fs.te_limits(1)[1] == "Tracking error limit of Fund 1: 20%."
    assert fs.te_limits(0) == fs.te_limits(None) == fs.te_limits(2, shown=False) == ([], "")
    # A key that cannot be read is named, and the chart is still drawn.
    for wrong in ("30-45", "30%,45%", "-3,5", "nan", "30,"):
        monkeypatch.setenv("TE_LIMITS_F2", wrong)
        rules, said = fs.te_limits(2)
        assert rules == [] and "TE_LIMITS_F2" in said


def test_a_portfolio_reads_as_the_fund_type_it_ends_in():
    assert [fs.fund_type(p) for p in FUNDS] == [3, None, 2, None, None]


def _rolling(points, fund=3):
    def service(procode, window, start, end, method):
        return {"fund": fund, "house": "HOUSE", "series": [
            {"afp": "OTHER", "house": False, "points": points}, {"afp": "HOUSE", "house": True, "points": points}]}
    return service


def test_the_ex_post_tracking_error_draws_the_limits_unless_hidden(risk_desk, monkeypatch):
    monkeypatch.setattr(fs.benchmarks, "rolling_te", _rolling([["2026-11-26", 0.05]]))
    shown, hidden, bad = _render_risk(
        {"key": "bench.rolling_te"}, {"key": "bench.rolling_te", "params": {"limits": "hide"}},
        {"key": "bench.rolling_te", "params": {"limits": "maybe"}})
    assert [r["at"] for r in shown["rules"]] == [40.0, 50.0] and "limits of Fund 3" in shown["note"]
    assert hidden["rules"] == [] and "note" not in hidden
    assert bad["kind"] == "error" and "Show or Hide" in bad["error"]


def test_ex_ante_and_ex_post_share_a_chart(risk_desk, monkeypatch):
    monkeypatch.setattr(fs.risk, "series", lambda *a, **k: [
        {"date": "2026-10-02", "te": 0.021, "beta": 0.9}, {"date": "2026-10-09", "te": 0.020, "beta": 0.95}])
    monkeypatch.setattr(fs.benchmarks, "rolling_te", _rolling([["2026-10-08", 0.05], ["2026-10-09", 0.06]]))
    monkeypatch.setattr(fs.benchmarks, "rolling_beta", _rolling([["2026-10-09", 1.1]]))
    te, beta, every = _render_risk(
        {"key": "risk.te_ante_post"}, {"key": "risk.beta_ante_post", "params": {"method": "ewma"}},
        {"key": "risk.te_ante_post", "params": {"ex_post_of": "all", "limits": "hide"}})

    assert [(t["name"], t["short"], t.get("dash")) for t in te["traces"]] == [
        ("Ex-ante · Fondo 3", "Ex-ante", "dot"), ("Ex-post · HOUSE F3", "Ex-post", None)]
    assert te["traces"][0]["y"] == pytest.approx([2.1, 2.0]) and te["traces"][1]["y"] == pytest.approx([5.0, 6.0])
    # The estimate is a neutral, dotted line of normal weight; the color and
    # the weight of the house stay with what its returns realized.
    ante, post = te["traces"]
    assert ante["estimate"] is True and ante["house"] is False and "color_of" not in ante
    assert post["house"] is True and post["color_of"] == "HOUSE" and "estimate" not in post
    assert "Ex-ante (gray, dotted)" in te["note"]
    assert [r["at"] for r in te["rules"]] == [40.0, 50.0] and "not drawn" not in te["note"]
    assert te["subtitle"] == ("Fondo 3 vs Index · ex-ante Equal weights · 3 years · "
                              "ex-post 60-day window · YTD")

    assert beta["traces"][0]["y"] == [0.9, 0.95] and beta["traces"][1]["y"] == [1.1]
    assert [(r["label"], r["strong"]) for r in beta["rules"]] == [("beta 1", True)] and "y_suffix" not in beta
    assert "ex-post EWMA" in beta["subtitle"]

    assert [t["short"] for t in every["traces"]] == ["Ex-ante", "OTH", "HOU"] and every["rules"] == []


def test_a_combined_chart_draws_the_side_it_has_and_says_what_lacks(risk_desk, monkeypatch):
    monkeypatch.setattr(fs.risk, "series", lambda *a, **k: [])
    monkeypatch.setattr(fs.benchmarks, "rolling_te", _rolling([["2026-10-09", 0.06]]))
    (half,) = _render_risk({"key": "risk.te_ante_post"})
    assert [t["short"] for t in half["traces"]] == ["Ex-post"] and "Ex-ante not drawn" in half["note"]
    assert [r["at"] for r in half["rules"]] == [40.0, 50.0]
    monkeypatch.setattr(fs.benchmarks, "rolling_te", _rolling([]))
    (none,) = _render_risk({"key": "risk.te_ante_post"})
    assert none["kind"] == "error" and "Ex-ante" in none["error"] and "Ex-post" in none["error"]


def test_a_combined_chart_of_two_funds_says_so_and_draws_no_limits(risk_desk, monkeypatch):
    monkeypatch.setattr(fs.risk, "series", lambda *a, **k: [{"date": "2026-10-09", "te": 0.02}])
    monkeypatch.setattr(fs.benchmarks, "rolling_te", _rolling([["2026-10-09", 0.06]]))
    (chart,) = _render_risk({"key": "risk.te_ante_post", "params": {"portfolio": 3}})     # Fondo 2, index of 3
    assert chart["rules"] == [] and "different funds: Fondo 2 and Fund 3" in chart["note"]


def test_a_block_that_meets_an_older_schema_says_what_to_run(risk_desk, monkeypatch):
    import psycopg

    def series(*args, **kwargs):
        raise psycopg.errors.UndefinedColumn('column "beta" does not exist')

    monkeypatch.setattr(fs.risk, "series", series)
    (block,) = _render_risk({"key": "risk.beta_history"})
    assert block["kind"] == "error" and "Crear base.bat" in block["error"]
