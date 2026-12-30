# web/api/services/factsheets.py
# ---------------------------------------------------------------------------
# Factsheets: sheets a team composes from the platform's own tables, charts
# and figures. For now the catalog covers three modules: SPP Unit Value,
# Benchmarks and Risk.
#
# Three parts:
#
#   The catalog   every block a sheet can hold, declared with @block: its
#                 key, the module it comes from, what it shows and the
#                 parameters it takes. A block is a FUNCTION that calls the
#                 same service the screen calls (spp.windows,
#                 benchmarks.rolling_alpha, risk.tracking_error...), so a
#                 sheet cannot print a figure the screen would not.
#
#   The render    render(sheet) runs each block at one control date and one
#                 fund type and returns it in a few plain shapes - table,
#                 chart, stats, text, heading - already formatted. The
#                 preview on screen and the PDF both draw those shapes and
#                 nothing else, which keeps them identical and lets a new
#                 block appear in both without touching either.
#
#   The templates what a team saved: name, team, fund, the sheet's settings
#                 and the ordered list of {key, title, params, width,
#                 height}. Never the figures.
#
# The sheet is a grid of six columns: a block takes a third, a half, two
# thirds or the whole width, and consecutive blocks share a row while they
# fit - two charts side by side, a chart next to its commentary. A chart
# also has a height. Layout travels with the block and is the same on
# screen and on paper.
#
# Titles follow one rule, so a sheet reads as one document: what is
# measured first (with 'Ex-ante' or 'Ex-post' before a risk and 'Rolling'
# or 'Cumulative' before an alpha), then against whom ('by AFP', 'vs
# benchmark') when the measure does not say it, then the form ('history',
# 'summary', 'distribution', 'contributors', 'detail').
#
# A block that fails (no benchmark for the fund, no data in the window)
# renders as a block that says why; the rest of the sheet still prints.
#
# The sheet is made for a fund TYPE (0 to 3). The Risk blocks read a
# PORTFOLIO, the fund of the Risk screen's pill: each takes one, and left
# blank it is the house's own account whose code or name ends in the
# sheet's fund number, when exactly one does (fund_portfolios).
# ---------------------------------------------------------------------------

from __future__ import annotations

import datetime as dt
import logging
import re

import pandas as pd
import psycopg
from psycopg.types.json import Jsonb

from src.db.connection import get_connection
from src.pipelines.prices.sbs.valor_cuota import afps
from src.shared.env import optional
from web.api.services import benchmarks, portfolios, risk, spp

logger = logging.getLogger(__name__)

PERIODS = ("MTD", "YTD", "FY", "1M", "3M", "6M", "1Y", "3Y", "5Y")
# The reference date of the return tables each period starts at, where
# there is one: the CLOSE the tables use as base (30/10 when 31/10 was a
# Saturday), so a chart starts on the same day as its column.
_PERIOD_BASE = {"MTD": "month", "YTD": "year", "FY": "fy", "3M": "m3", "6M": "m6",
                "1Y": "m12", "3Y": "a3", "5Y": "a5"}
_MONTHS_BACK = {"1M": 1, "3M": 3, "6M": 6, "1Y": 12, "3Y": 36, "5Y": 60}
MAX_BLOCKS = 40
MAX_TEXT = 4000
# Columns of the sheet's six-column grid each width takes.
WIDTHS = {"third": 2, "half": 3, "two_thirds": 4, "full": 6}
HEIGHTS = ("short", "normal", "tall")
ORIENTATIONS = ("portrait", "landscape")


def layout_of(item: dict, kind: str | None = None) -> dict:
    """The width and height a block is drawn with: what was asked when it
    is one of the known ones, else the whole width and the normal height.
    A heading always spans the sheet. PURE."""
    width = item.get("width") if item.get("width") in WIDTHS else "full"
    height = item.get("height") if item.get("height") in HEIGHTS else "normal"
    return {"width": "full" if kind == "heading" else width, "height": height}


def rows_of(blocks: list[dict]) -> list[list[dict]]:
    """
    The blocks arranged in the rows they print in: consecutive blocks
    share a row while their widths fit the six columns; a heading takes a
    row of its own. PURE - the screen and the PDF follow the same rule
    (CSS grid and pdf.js), and this is its statement in one place.
    """
    rows, used = [], 0
    for b in blocks:
        span = WIDTHS[layout_of(b, b.get("kind"))["width"]]
        if not rows or used + span > 6:
            rows.append([])
            used = 0
        rows[-1].append(b)
        used += span
    return rows


class BlockError(ValueError):
    """A block cannot be drawn as asked; the message is shown in its place."""


# ---- Pure helpers ------------------------------------------------------------

def period_start(period: str, control: dt.date) -> dt.date:
    """
    The date a period is read from, counting back from the control date.
    MTD, YTD and FY start at the last day of the prior period (the close
    the return tables use as base); the rest go back whole months.
    """
    if period == "MTD":
        return control.replace(day=1) - dt.timedelta(days=1)
    if period == "YTD":
        return dt.date(control.year - 1, 12, 31)
    if period == "FY":
        return spp.fiscal_year_start(control) - dt.timedelta(days=1)
    if period in _MONTHS_BACK:
        return spp._months_back(control, _MONTHS_BACK[period])
    raise BlockError(f"Unknown period '{period}'.")


def fmt_return(v, unit: str, digits: int = 0) -> str:
    """A return as the tables print it: whole basis points without suffix,
    percent with two decimals, both signed."""
    if v is None or pd.isna(v):
        return "-"
    x = round(v * 100, 2) if unit == "pct" else round(v * 10000, digits)
    sign = "+" if x > 0 else ("-" if x < 0 else "")
    return f"{sign}{abs(x):,.{2 if unit == 'pct' else digits}f}" + ("%" if unit == "pct" else "")


def fmt_pct(v, signed: bool = False, digits: int = 2) -> str:
    if v is None or pd.isna(v):
        return "-"
    x = round(v * 100, digits)
    sign = ("+" if x > 0 else "-" if x < 0 else "") if signed else ("-" if x < 0 else "")
    return f"{sign}{abs(x):,.{digits}f}%"


def fmt_plain(v, digits: int = 2) -> str:
    """A plain number (a beta, a correlation): no sign unless negative."""
    return "-" if v is None or pd.isna(v) else f"{v:,.{digits}f}"


def fmt_ratio(v) -> str:
    if v is None or pd.isna(v):
        return "-"
    x = round(v, 2)
    return f"{'+' if x > 0 else '-' if x < 0 else ''}{abs(x):,.2f}"


def fmt_sigma(z) -> str:
    return "-" if z is None else f"{'+' if z > 0 else '-' if z < 0 else ''}{abs(z):,.2f}σ"


def fmt_date(d) -> str:
    return pd.Timestamp(str(d)).date().strftime("%d/%m/%Y")


def tone(v, scale: float = 10000, digits: int = 0):
    """'pos' / 'neg' / None for a figure, judged on what is printed: a
    return that rounds to zero carries no color."""
    if v is None or pd.isna(v):
        return None
    x = round(v * scale, digits)
    return "pos" if x > 0 else ("neg" if x < 0 else None)


def short_afp(name) -> str:
    """An AFP in a label at the end of a line: its first three letters
    (HAB, INT, PRI, PRO); 'PROFUTURO F3' is PRO too."""
    return re.sub(r" F\d$", "", str(name or ""))[:3].upper()


def short_benchmark(fund, index: int = 0, count: int = 1) -> str:
    """A benchmark in a label: BMK plus the fund type it is assigned to
    (BMK3); several of one fund in a chart take a letter (BMK3a, BMK3b)."""
    return f"BMK{'' if fund is None else fund}" + (chr(97 + index) if count > 1 else "")


def short_names(lines: list[dict], fund) -> dict:
    """{name: short name} of the lines of one chart. `lines`: dicts with
    'name' and a truthy 'benchmark' on the benchmarks. PURE."""
    benchmarks = [s["name"] for s in lines if s.get("benchmark")]
    return {s["name"]: (short_benchmark(fund, benchmarks.index(s["name"]), len(benchmarks))
                        if s.get("benchmark") else short_afp(s["name"])) for s in lines}


def rebase(lines: list[dict]) -> list[dict]:
    """
    Level series rebased to 100 on the first date EVERY one has, so all
    lines leave the same point. `lines`: [{"name", "points": [[date, v]]}];
    series without points are dropped. PURE.
    """
    lines = [s for s in lines if s.get("points")]
    if not lines:
        return []
    start = max(s["points"][0][0] for s in lines)
    out = []
    for s in lines:
        pts = [p for p in s["points"] if p[0] >= start]
        if not pts or not pts[0][1]:
            continue
        out.append({**s, "points": [[d, v / pts[0][1] * 100.0] for d, v in pts]})
    return out


# Days a benchmark may start after the funds and still be drawn with them.
BENCH_LATE_DAYS = 7


def cumulative_alpha(lines: list[dict], house: str) -> list[dict]:
    """
    The house's cumulative return minus each other line's, in basis points,
    from the first date every series has and on the dates the house quotes
    (the Panel's alphaOf). PURE.
    """
    based = rebase(lines)
    own = next((s for s in based if s["name"] == house), None)
    if own is None:
        return []
    mine = dict(own["points"])
    out = []
    for s in based:
        if s["name"] == house:
            continue
        pts = [[d, (mine[d] - v) * 100.0] for d, v in s["points"] if d in mine]
        if pts:
            out.append({**s, "points": pts})
    return out


def covering_benchmarks(lines: list[dict], house: str) -> tuple[list[dict], list[str]]:
    """
    The lines a comparison over a whole period can draw, and the names of
    the benchmarks left out of it. Every line is rebased on the first date
    all of them have, so an index whose history starts well into the period
    would cut the AFPs' to its own: it is left out instead. A benchmark
    keeps only the dates the house quotes. PURE.
    """
    funds = [s for s in lines if not s.get("benchmark") and s["points"]]
    mine = {p[0] for s in funds if s["name"] == house for p in s["points"]}
    if not mine:
        return funds, []
    start = pd.Timestamp(max(s["points"][0][0] for s in funds))
    kept, left_out = [], []
    for s in (s for s in lines if s.get("benchmark")):
        pts = [p for p in s["points"] if p[0] in mine]
        if pts and (pd.Timestamp(pts[0][0]) - start).days <= BENCH_LATE_DAYS:
            kept.append({**s, "points": pts})
        else:
            left_out.append(s["name"])
    return funds + kept, left_out


def fund_portfolios(rows: list[dict], fund: int) -> list[dict]:
    """
    The house's own accounts that read as one fund type: those whose code
    or name ends in the fund's number (FONDO3, 'Fondo 3'; not '13').
    `rows`: portfolios as /api/portfolios lists them. PURE.
    """
    ends = re.compile(rf"(?<!\d){int(fund)}$")
    return [p for p in rows if p.get("portfolio_type") == "own_account"
            and (ends.search(str(p.get("procode") or "").strip())
                 or ends.search(str(p.get("display_name") or "").strip()))]


# What the Risk screen's "Contributions" selector decomposes: the row field
# of each view, the field with its share where the service gives one, and
# the total of the answer the rows sum to.
RISK_VIEWS = {
    "active": {"label": "TE · on active weights", "title": "on active weights",
               "field": "contribution", "share": "share", "total": "te", "of": "tracking error"},
    "bench": {"label": "TE · versus benchmark", "title": "versus benchmark",
              "field": "contribution_bench", "share": "share_bench", "total": "te",
              "of": "tracking error"},
    "beta": {"label": "Beta", "title": "beta to the benchmark",
             "field": "beta_contribution", "share": None, "total": "beta", "of": "beta"},
    "vol": {"label": "Volatility", "title": "fund volatility",
            "field": "vol_contribution", "share": None, "total": "vol", "of": "volatility"},
}
# The covariance estimators of the Risk screen: the half-life in days, or
# equal weights over the window.
RISK_ESTIMATORS = {
    "equal": "Equal weights · 3 years",
    "126": "EWMA · half-life 126 days",
    "63": "EWMA · half-life 63 days",
    "11.2": "EWMA · λ 0.94 (11.2 days)",
}
RISK_TOP_DEFAULT = 15
RISK_TOP_MAX = 60


# The levels of annualized tracking error a fund type is followed against,
# in percent, live in this machine's .env and never in the code: they are
# the house's own. One key per fund type, levels separated by commas
# (TE_LIMITS_F<fund>=<low>,<high>); a fund without its key draws none.
TE_LIMITS_KEY = "TE_LIMITS_F{}"


def te_limits(fund, shown: bool = True) -> tuple[list[dict], str]:
    """The rules of a tracking error chart at the limits of a fund type,
    and the sentence for its note; nothing for a fund without them. A key
    that cannot be read draws no rule and the note names it."""
    if fund is None or not shown:
        return [], ""
    key = TE_LIMITS_KEY.format(fund)
    raw = optional(key)
    if not raw:
        return [], ""
    try:
        levels = sorted({float(v) for v in raw.split(",")})
        if not all(0 < v < 100 for v in levels):
            raise ValueError
    except ValueError:
        return [], (f"Limits not drawn: {key} in the .env has to be percents separated by commas, "
                    f"with a point for decimals.")
    return ([{"axis": "y", "at": v, "label": f"limit {v:g}%", "limit": True, "strong": False}
             for v in levels],
            f"Tracking error limit{'s' if len(levels) > 1 else ''} of Fund {fund}: "
            f"{' and '.join(f'{v:g}%' for v in levels)}.")


def fund_type(portfolio: dict):
    """The fund type one of the house's own accounts reads as (its code or
    name ends in the number), or None. PURE."""
    return next((f for f in range(10) if fund_portfolios([portfolio], f)), None)


def risk_rows(base: dict, view: str) -> list[dict]:
    """
    The rows of one view of the Risk screen, largest contribution first
    (in absolute size): each row of the answer with the view's own
    `contribution` and `share`. Versus the benchmark, the NAV the model did
    not see is a row of its own, so the column still sums to the tracking
    error. `base`: the answer of risk.tracking_error. PURE.
    """
    spec = RISK_VIEWS[view]
    whole = base.get(spec["total"])
    out = []
    for r in base.get("rows") or []:
        c = r.get(spec["field"]) or 0.0
        share = (r.get(spec["share"]) or 0.0) if spec["share"] else (c / whole if whole else None)
        out.append({**r, "contribution": c, "share": share})
    uncovered = base.get("uncovered_bench") or 0.0
    if view == "bench" and abs(uncovered) > 1e-9:
        out.append({"key": "__uncovered", "name": "Uncovered NAV", "kind": "uncovered", "tier": "",
                    "w_port": 1 - (base.get("w_port_sum") or 0.0), "w_bench": 0.0, "active": None,
                    "contribution": uncovered,
                    "share": uncovered / base["te"] if base.get("te") else None})
    return sorted(out, key=lambda r: abs(r["contribution"]), reverse=True)


def risk_coverage(base: dict):
    """The share of the active weight that sits on names with full
    history (the screen's Coverage tile); None without active weight. PURE."""
    rows = base.get("rows") or []
    gross = sum(abs(r.get("active") or 0.0) for r in rows)
    full = sum(abs(r.get("active") or 0.0) for r in rows if r.get("tier") == "full")
    return full / gross if gross else None


# ---- The catalog -------------------------------------------------------------

CATALOG: dict[str, dict] = {}


def block(key: str, module: str, kind: str, title: str, description: str, params=()):
    """Registers a block of the catalog. `params`: the inputs the editor
    offers, each {"key", "label", "type", "default"}; `type` is one of
    period, window, months, benchmark, against, text, portfolio, count,
    choice (which lists its `options`: [[value, label], ...])."""
    def register(fn):
        CATALOG[key] = {"key": key, "module": module, "kind": kind, "title": title,
                        "description": description, "params": list(params), "fn": fn}
        return fn
    return register


P_PERIOD = {"key": "period", "label": "Period", "type": "period", "default": "YTD"}
P_BENCH = {"key": "benchmark", "label": "Benchmark", "type": "benchmark", "default": ""}
P_WINDOW = {"key": "window", "label": "Window (days)", "type": "window",
            "default": benchmarks.ROLLING_WINDOW_DEFAULT}
# The weights of the rolling tracking error and beta. `unless` hides the
# window in the editor while the named parameter has that value: the
# exponential weights do not use it.
ROLLING_WEIGHTS = {"equal": "Equal weights", "ewma": f"EWMA · λ {benchmarks.EWMA_LAMBDA}"}
P_WEIGHTS = {"key": "method", "label": "Weights", "type": "choice", "default": "equal",
             "options": [[k, v] for k, v in ROLLING_WEIGHTS.items()]}
P_WINDOW_EQUAL = {**P_WINDOW, "unless": ["method", "ewma"]}
# One reference or several, as one plain value: their keys ('benchmark',
# AFP names) joined by commas.
P_AGAINST = {"key": "against", "label": "Against", "type": "against",
             "default": benchmarks.AGAINST_BENCHMARK}
P_TEXT = {"key": "text", "label": "Text", "type": "text", "default": ""}
# The fund of the Risk screen's pill, as its portfolio_id; blank is the
# sheet's own fund (Context.portfolio).
P_PORTFOLIO = {"key": "portfolio", "label": "Portfolio", "type": "portfolio", "default": ""}
P_ESTIMATOR = {"key": "estimator", "label": "Covariance", "type": "choice", "default": "equal",
               "options": [[k, v] for k, v in RISK_ESTIMATORS.items()]}
P_RISK_VIEW = {"key": "view", "label": "Contributions", "type": "choice", "default": "active",
               "options": [[k, v["label"]] for k, v in RISK_VIEWS.items()]}
P_TOP = {"key": "top", "label": "Lines", "type": "count", "default": RISK_TOP_DEFAULT}
# The Show / Hide of the SPP screen's return tables: whether the benchmarks
# assigned to the fund are rows of the table.
P_BENCH_ROWS = {"key": "benchmark_rows", "label": "Benchmarks", "type": "choice", "default": "show",
                "options": [["show", "Show"], ["hide", "Hide"]]}

# Whether a tracking error chart draws the limits of its fund (te_limits).
P_LIMITS = {"key": "limits", "label": "TE limits", "type": "choice", "default": "show",
            "options": [["show", "Show"], ["hide", "Hide"]]}
# Whose ex-post lines go next to the fund's ex-ante one.
P_EX_POST_OF = {"key": "ex_post_of", "label": "Ex-post of", "type": "choice", "default": "house",
                "options": [["house", "Our fund"], ["all", "Every AFP"]]}


def catalog() -> list[dict]:
    """The catalog as the editor reads it, in declaration order."""
    return [{k: v for k, v in b.items() if k != "fn"} for b in CATALOG.values()]


# ---- Context of one render ---------------------------------------------------

class Context:
    """What every block of a sheet shares: the fund type, the control date
    (snapped to the unit value book's last close on or before it) and the
    reads several blocks would otherwise repeat."""

    def __init__(self, fund: int, day=None):
        self.fund = int(fund)
        self.day = day
        self._windows = None
        self._control = None
        self._list = None
        self._funds = None
        self._risk = {}

    @property
    def house(self) -> str:
        return spp.house()

    def windows(self) -> dict:
        if self._windows is None:
            self._windows = spp.windows(self.day, "valor_cuota")
        return self._windows

    @property
    def control(self) -> dt.date:
        if self._control is None:
            control = self.windows().get("control")
            if not control:
                raise BlockError("The unit value book has no data on or before the control date.")
            self._control = pd.Timestamp(control).date()
        return self._control

    def benchmark(self, params: dict) -> dict:
        """The benchmark a block asks for; without one, the first index
        assigned to the sheet's fund."""
        if self._list is None:
            self._list = benchmarks.list_benchmarks()
        asked = str(params.get("benchmark") or "").strip()
        if asked:
            found = next((b for b in self._list if b["procode"] == asked), None)
            if found is None:
                raise BlockError(f"Benchmark '{asked}' does not exist any more.")
            return found
        found = next((b for b in self._list if b.get("fund") == self.fund and b.get("points")), None)
        if found is None:
            raise BlockError(f"No benchmark with computed levels is assigned to Fund {self.fund}.")
        return found

    def portfolio(self, params: dict) -> dict:
        """The portfolio a block asks for; without one, the house's own
        account that reads as the sheet's fund type."""
        if self._funds is None:
            self._funds = [p for p in portfolios.list_portfolios()
                           if p.get("portfolio_type") != "benchmark"]
        asked = params.get("portfolio")
        if asked not in (None, ""):
            try:
                wanted = int(asked)
            except (TypeError, ValueError):
                raise BlockError("The portfolio of this block is not valid: choose it again.") from None
            found = next((p for p in self._funds if p["portfolio_id"] == wanted), None)
            if found is None:
                raise BlockError(f"Portfolio {wanted} does not exist any more: choose it again.")
            return found
        found = fund_portfolios(self._funds, self.fund)
        if len(found) != 1:
            raise BlockError(
                f"Choose the portfolio of this block: {'more than one' if found else 'none'} of "
                f"the registered portfolios reads as Fund {self.fund}.")
        return found[0]

    def risk(self, params: dict) -> dict:
        """The ex-ante risk of a portfolio against a benchmark at the
        control date, as the Risk screen reads it: {"base", "fund",
        "benchmark", "estimator", "halflife"}. Blocks of one sheet that ask
        for the same pair and covariance share the answer."""
        fund, bench = self.portfolio(params), self.benchmark(params)
        estimator, halflife = _estimator(params)
        key = (fund["portfolio_id"], bench["procode"], estimator)
        if key not in self._risk:
            try:
                base = risk.tracking_error(fund["portfolio_id"], bench["procode"], self.control,
                                           halflife_days=halflife)
            except (LookupError, ValueError) as exc:
                raise BlockError(str(exc)) from None
            self._risk[key] = base
        return {"base": self._risk[key], "fund": fund, "benchmark": bench,
                "estimator": estimator, "halflife": halflife}

    def span(self, params: dict) -> tuple[dt.date, dt.date, str]:
        period = params.get("period") or "YTD"
        start = period_start(period, self.control)
        base = (self.windows().get("dates") or {}).get(_PERIOD_BASE.get(period))
        if base:
            start = pd.Timestamp(base).date()
        return start, self.control, period


def _window(params: dict) -> int:
    try:
        n = int(params.get("window") or benchmarks.ROLLING_WINDOW_DEFAULT)
    except (TypeError, ValueError):
        raise BlockError("The window is a whole number of days.") from None
    if not benchmarks.ROLLING_WINDOW_MIN <= n <= benchmarks.ROLLING_WINDOW_MAX:
        raise BlockError(f"The window goes from {benchmarks.ROLLING_WINDOW_MIN} "
                         f"to {benchmarks.ROLLING_WINDOW_MAX} days.")
    return n


def _weights(params: dict) -> tuple[str, int, str]:
    """How a rolling block weighs its returns: the method, the window and
    both in words for the subtitle."""
    method = str(params.get("method") or "equal")
    if method not in ROLLING_WEIGHTS:
        raise BlockError(f"'{method}' is not a weighting of the rolling charts.")
    if method == "ewma":
        return method, benchmarks.EWMA_HISTORY, ROLLING_WEIGHTS[method]
    window = _window(params)
    return method, window, f"{window}-day window"


def _too_short(method: str, window: int, period: str) -> str:
    return (f"Not enough common history in {period}: the exponential weights need "
            f"{benchmarks.EWMA_MIN_RETURNS} daily returns." if method == "ewma"
            else f"Not enough common history for a window of {window} days in {period}.")


_EWMA_NOTE = ("Each day weighs 0.94 times the next one (a half-life of 11.2 days): the last "
              "weeks count the most.")


def _estimator(params: dict) -> tuple[str, float | None]:
    """The covariance a block asks for: its key and the half-life in days
    (None for equal weights)."""
    key = str(params.get("estimator") or "equal")
    if key not in RISK_ESTIMATORS:
        raise BlockError(f"'{key}' is not a covariance of the Risk screen.")
    return key, (None if key == "equal" else float(key))


def _top(params: dict) -> int:
    try:
        n = int(params.get("top") or RISK_TOP_DEFAULT)
    except (TypeError, ValueError):
        raise BlockError("Lines is a whole number.") from None
    if not 1 <= n <= RISK_TOP_MAX:
        raise BlockError(f"Lines goes from 1 to {RISK_TOP_MAX}.")
    return n


def _limits(params: dict, fund) -> tuple[list[dict], str]:
    """The limits a tracking error block draws, unless it hides them."""
    shown = str(params.get("limits") or "show")
    if shown not in ("show", "hide"):
        raise BlockError("TE limits is Show or Hide.")
    return te_limits(fund, shown == "show")


def _note(*parts: str) -> dict:
    """The note of a block out of the sentences that apply; none, no note."""
    text = " ".join(p.strip() for p in parts if p)
    return {"note": text} if text else {}


def _line(name: str, points: list, house: bool = False, **more) -> dict:
    return {"name": name, "type": "line", "house": house,
            "x": [p[0] for p in points], "y": [p[1] for p in points], **more}


def _house_first(rows: list[dict], house: str) -> list[dict]:
    """The house, then the benchmarks it is measured against, then the
    other AFPs; each group in the order it came."""
    return sorted(rows, key=lambda r: 1 if r.get("benchmark") else (0 if r["afp"] == house else 2))


# ---- SPP unit value ----------------------------------------------------------

SHADED_WINDOWS = ("mtd", "ytd", "fy")


def _returns_table(ctx: Context, rows: list[dict], label_of, benchmarks: bool = True) -> dict:
    w = ctx.windows()
    cols = [c for c in w["return_columns"] if c[2] != "level"]
    rows = _house_first([r for r in rows if r["fund"] == ctx.fund
                         and (benchmarks or not r.get("benchmark"))], ctx.house)
    if not rows:
        raise BlockError(f"No unit value series for Fund {ctx.fund}.")
    body = [{"cells": [label_of(r)] + [fmt_return(r["values"].get(c[0]), c[2]) for c in cols],
             "tones": [None] + [tone(r["values"].get(c[0]), 100 if c[2] == "pct" else 10000,
                                     2 if c[2] == "pct" else 0) for c in cols],
             "bold": r["afp"] == ctx.house} for r in rows]
    # The house's place in each window, on the returns themselves (the
    # relative table's differences rank the same) and among the AFPs
    # alone: a benchmark is a row of the table but does not compete.
    rank = next(iter(spp.house_ranks(
        [r for r in w["absolute"] if r["fund"] == ctx.fund], ctx.house, [c[0] for c in cols])), None)
    note = ""
    if rank is not None:
        body.append({"cells": ["Rank"] + [
            "-" if rank["values"][c[0]] is None else str(rank["values"][c[0]]) for c in cols],
            "tones": [None] * (len(cols) + 1), "muted": True})
        note = (f" Rank: {ctx.house}'s place in each window among the AFPs, "
                "1 the highest return; the benchmarks do not count.")
    return {
        "kind": "table",
        # The shade goes down the three windows the desk is measured on,
        # as in the Panel's tables; the house row is bold alone.
        "columns": [{"label": "", "align": "left"}] + [
            {"label": c[1], **({"shade": True} if c[0] in SHADED_WINDOWS else {})} for c in cols],
        "rows": body,
        "note": "Newest on the left. Up to 6M in whole basis points; from YTD on in percent; "
                "3Y, 5Y and 10Y annualized. The daily columns are that day's move." + note,
    }


@block("spp.returns_absolute", "SPP Unit Value", "table", "Absolute returns by AFP",
       "The return of every AFP's fund (and of the benchmarks assigned to it) over the "
       "standard windows, at the control date.")
def spp_returns_absolute(ctx: Context, params: dict) -> dict:
    out = _returns_table(ctx, ctx.windows()["absolute"], lambda r: r["afp"])
    out["subtitle"] = f"Fund {ctx.fund} · absolute returns"
    return out


@block("spp.returns_relative", "SPP Unit Value", "table", "Relative returns by AFP",
       "The house fund's return and its difference against each competitor and each "
       "assigned benchmark, over the standard windows. The benchmarks can be left out.",
       params=[P_BENCH_ROWS])
def spp_returns_relative(ctx: Context, params: dict) -> dict:
    shown = str(params.get("benchmark_rows") or "show")
    if shown not in ("show", "hide"):
        raise BlockError("Benchmarks is Show or Hide.")
    out = _returns_table(
        ctx, ctx.windows()["relative"],
        lambda r: r["afp"] if r.get("absolute") else f"vs {r['afp']}",
        benchmarks=shown == "show")
    out["subtitle"] = f"Fund {ctx.fund} · {ctx.house} (absolute) and {ctx.house} minus each one"
    return out


def _fund_lines(ctx: Context, params: dict) -> tuple[list[dict], dt.date, str, str]:
    """The AFPs' unit values and the benchmarks that cover the period, its
    end and name, and the sentence for the note on the ones left out."""
    start, end, period = ctx.span(params)
    data = spp.series(ctx.fund, None, "valor_cuota", start, end, benchmarks=True)
    lines = [{"name": s["afp"], "points": s["points"], "benchmark": bool(s.get("benchmark"))}
             for s in data["series"]]
    lines, left_out = covering_benchmarks(lines, ctx.house)
    missing = (f" Not drawn, without levels from the start of the period: {', '.join(left_out)}."
               if left_out else "")
    return lines, end, period, missing


@block("spp.unit_value_chart", "SPP Unit Value", "chart", "Unit value by AFP",
       "The unit value of every AFP's fund and of the assigned benchmarks, rebased to 100 "
       "at the start of the period.", params=[P_PERIOD])
def spp_unit_value_chart(ctx: Context, params: dict) -> dict:
    lines, end, period, missing = _fund_lines(ctx, params)
    based = rebase(lines)
    if not based:
        raise BlockError("No unit values in the period.")
    short = short_names(based, ctx.fund)
    return {"kind": "chart",
            "subtitle": f"Fund {ctx.fund} · {period} · {fmt_date(based[0]['points'][0][0])} to {fmt_date(end)}",
            "traces": [_line(s["name"], s["points"], s["name"] == ctx.house, short=short[s["name"]],
                             benchmark=s["benchmark"], dash="dot" if s["benchmark"] else None)
                       for s in based],
            "y_title": "Base 100", "note": "Every line starts at 100 on the first date all of them have." + missing}


@block("spp.alpha_chart", "SPP Unit Value", "chart", "Cumulative alpha by AFP",
       "The house fund's cumulative return minus each competitor's and each assigned "
       "benchmark's, in basis points, over the period.", params=[P_PERIOD])
def spp_alpha_chart(ctx: Context, params: dict) -> dict:
    lines, end, period, missing = _fund_lines(ctx, params)
    curves = cumulative_alpha(lines, ctx.house)
    if not curves:
        raise BlockError("Not enough data in the period for an alpha.")
    short = short_names(curves, ctx.fund)
    return {"kind": "chart",
            "subtitle": f"{ctx.house} F{ctx.fund} minus each one · {period} · "
                        f"{fmt_date(curves[0]['points'][0][0])} to {fmt_date(end)}",
            "traces": [_line(s["name"], s["points"], short=short[s["name"]], benchmark=s["benchmark"],
                             dash="dot" if s["benchmark"] else None) for s in curves],
            "y_title": "Cumulative alpha (bps)", "y_suffix": " bps", "zero": True,
            "note": "Above zero the house is ahead of that line since the start of the period." + missing}


@block("spp.rank", "SPP Unit Value", "table", "Monthly rank by AFP",
       "The place of every AFP's fund among its competitors by monthly return, month by "
       "month, with the month to date first.",
       params=[{"key": "months", "label": "Months", "type": "months", "default": 12}])
def spp_rank(ctx: Context, params: dict) -> dict:
    try:
        months = max(1, min(36, int(params.get("months") or 12)))
    except (TypeError, ValueError):
        raise BlockError("Months is a whole number.") from None
    pos = spp.positions(ctx.day, months, "valor_cuota")
    rows = _house_first([r for r in pos["rows"] if r["fund"] == ctx.fund], ctx.house)
    if not rows:
        raise BlockError(f"Not enough closed months to rank Fund {ctx.fund}.")
    periods = pos["periods"][::-1]
    return {
        "kind": "table",
        "subtitle": f"Fund {ctx.fund} · 1 is the best return of the month among {len(rows)}",
        "columns": [{"label": "", "align": "left"}] + [{"label": p["label"]} for p in periods],
        "rows": [{"cells": [r["afp"]] + ["-" if r["ranks"].get(p["key"]) is None
                                         else str(r["ranks"][p["key"]]) for p in periods],
                  "tones": [None] + ["pos" if r["ranks"].get(p["key"]) == 1
                                     else "neg" if r["ranks"].get(p["key"]) == len(rows) else None
                                     for p in periods],
                  "bold": r["afp"] == ctx.house} for r in rows],
        "note": "Newest on the left. Each month is its close against the prior month's close.",
    }


# ---- Benchmarks --------------------------------------------------------------

@block("bench.windows", "Benchmarks", "table", "Performance vs benchmark",
       "The benchmark, the house fund and the fund's excess over the standard windows, "
       "with the tracking error, information ratio and beta of each window.", params=[P_BENCH])
def bench_windows(ctx: Context, params: dict) -> dict:
    b = ctx.benchmark(params)
    w = benchmarks.windows(b["procode"], ctx.day)
    if not w or not w.get("control"):
        raise BlockError(f"{b['display_name']} has no computed levels at the control date.")
    cols = w["columns"]

    def cell(r, c):
        v = r["values"].get(c[0])
        if r["kind"] == "te":
            return fmt_pct(v), None
        if r["kind"] == "ir":
            return fmt_ratio(v), tone(v, 1, 2)
        if r["kind"] == "beta":
            return ("-" if v is None else f"{v:,.2f}"), None
        return fmt_return(v, c[2]), tone(v, 100 if c[2] == "pct" else 10000, 2 if c[2] == "pct" else 0)

    rows = []
    for r in w["rows"]:
        cells = [cell(r, c) for c in cols]
        rows.append({"cells": [r["label"]] + [x[0] for x in cells],
                     "tones": [None] + [x[1] for x in cells], "bold": r["kind"] == "excess"})
    return {"kind": "table", "subtitle": f"{b['display_name']} · control {fmt_date(w['control'])}",
            "columns": [{"label": "", "align": "left"}] + [{"label": c[1]} for c in cols],
            "rows": rows,
            "note": "Up to 6M in whole basis points; from YTD on in percent. Tracking error is annualized, "
                    "in percent in every column, from the daily returns inside each window; beta is "
                    "the slope of the fund's daily returns on the index's. A window is empty when "
                    "the fund or the index has no data by its base date."}


@block("bench.level_chart", "Benchmarks", "chart", "Unit value vs benchmark",
       "The benchmark's level next to the house fund it is assigned to, both rebased to "
       "100 at the start of the period.", params=[P_BENCH, P_PERIOD])
def bench_level_chart(ctx: Context, params: dict) -> dict:
    b = ctx.benchmark(params)
    start, end, period = ctx.span(params)
    lv = benchmarks.levels_points(b["procode"], start, end)
    lines = [{"name": b["display_name"], "points": lv["points"], "benchmark": True}]
    if b.get("fund") is not None:
        own = spp.series(b["fund"], [ctx.house], "valor_cuota", start, end)["series"]
        lines += [{"name": f"{s['afp']} F{b['fund']}", "points": s["points"], "benchmark": False}
                  for s in own if s["afp"] == ctx.house]
    based = rebase(lines)
    if not based:
        raise BlockError(f"{b['display_name']} has no levels in the period.")
    return {"kind": "chart",
            "subtitle": f"{period} · {fmt_date(based[0]['points'][0][0])} to {fmt_date(end)}",
            "traces": [_line(s["name"], s["points"], not s["benchmark"], benchmark=s["benchmark"],
                             short=short_benchmark(b.get("fund")) if s["benchmark"] else short_afp(s["name"]))
                       for s in based],
            "y_title": "Base 100"}


@block("bench.alpha_chart", "Benchmarks", "chart", "Cumulative alpha vs benchmark",
       "The cumulative return of the house fund the benchmark is assigned to minus the "
       "benchmark's, in basis points, over the period.", params=[P_BENCH, P_PERIOD])
def bench_alpha_chart(ctx: Context, params: dict) -> dict:
    b = ctx.benchmark(params)
    if b.get("fund") is None:
        raise BlockError(f"{b['display_name']} is not assigned to a fund: assign it in "
                         "Benchmarks, Registry, to measure the fund's alpha.")
    start, end, period = ctx.span(params)
    levels = benchmarks.levels_points(b["procode"], start, end)["points"]
    own = next((s["points"] for s in spp.series(b["fund"], [ctx.house], "valor_cuota", start, end)["series"]
                if s["afp"] == ctx.house), [])
    # Only the dates both quote, as the Benchmarks screen does: the two are
    # rebased on the same day and the line leaves from zero.
    both = {p[0] for p in levels} & {p[0] for p in own}
    curves = cumulative_alpha(
        [{"name": ctx.house, "points": [p for p in own if p[0] in both]},
         {"name": b["display_name"], "points": [p for p in levels if p[0] in both]}], ctx.house)
    if not curves:
        raise BlockError(f"{ctx.house} F{b['fund']} and {b['display_name']} have no common dates in {period}.")
    points = curves[0]["points"]
    return {"kind": "chart",
            "subtitle": f"{ctx.house} F{b['fund']} minus {b['display_name']} · {period} · "
                        f"{fmt_date(points[0][0])} to {fmt_date(points[-1][0])}",
            "traces": [_line(f"{ctx.house} F{b['fund']} vs {b['display_name']}", points, True,
                             color_of=ctx.house,
                             short=f"{short_afp(ctx.house)} vs {short_benchmark(b['fund'])}")],
            "y_title": "Cumulative alpha (bps)", "y_suffix": " bps", "zero": True,
            "note": "Above zero the fund is ahead of the benchmark since the start of the period."}


@block("bench.risk", "Benchmarks", "stats", "Ex-post risk summary",
       "Volatility of the benchmark and of the house fund, tracking error and information "
       "ratio over the period, annualized from daily returns.", params=[P_BENCH, P_PERIOD])
def bench_risk(ctx: Context, params: dict) -> dict:
    b = ctx.benchmark(params)
    start, end, period = ctx.span(params)
    r = benchmarks.risk(b["procode"], start, end)
    items = [{"label": f"Volatility · {b['display_name']}", "value": fmt_pct(r["volatility"])}]
    if r.get("fund"):
        items += [
            {"label": f"Volatility · {r['fund']}", "value": fmt_pct(r["fund_volatility"])},
            {"label": "Tracking error", "value": fmt_pct(r["tracking_error"])},
            {"label": "Information ratio", "value": fmt_ratio(r["information_ratio"]),
             "tone": tone(r["information_ratio"], 1, 2)},
        ]
    return {"kind": "stats", "items": items,
            "subtitle": f"{period} · {r['observations']} daily returns"
                        + (f", {fmt_date(r['from'])} to {fmt_date(r['to'])}" if r.get("from") else ""),
            "note": "Annualized. A period under 20 returns gives no figure."}


@block("bench.composition", "Benchmarks", "table", "Benchmark composition",
       "The basket in force at the control date: each constituent, its conversion and its "
       "weight.", params=[P_BENCH])
def bench_composition(ctx: Context, params: dict) -> dict:
    b = ctx.benchmark(params)
    in_force = [v for v in benchmarks.versions(b["procode"])
                if str(v["effective_from"]) <= str(ctx.control)]
    if not in_force:
        raise BlockError(f"{b['display_name']} has no version in force at the control date.")
    v = max(in_force, key=lambda x: (str(x["effective_from"]), x["version_id"]))

    def conversion(c):
        text = (f"× {c['fx_procode']}" if c["fx_procode"] else "") \
            + (f" ÷ {c['fx_divisor_procode']}" if c["fx_divisor_procode"] else "")
        return text.strip() or "-"

    return {"kind": "table",
            "subtitle": f"{b['display_name']} · version {v['version_id']}, from {fmt_date(v['effective_from'])}",
            "columns": [{"label": "Constituent", "align": "left"}, {"label": "Series", "align": "left"},
                        {"label": "Conversion", "align": "left"}, {"label": "Weight"}],
            "rows": [{"cells": [c["label"], c["procode"], conversion(c),
                                f"{c['weight'] * 100:,.2f}%"], "tones": [None] * 4, "bold": False}
                     for c in v["constituents"]]}


@block("bench.rolling_te", "Benchmarks", "chart", "Ex-post tracking error history",
       "The annualized tracking error of every AFP's fund against the benchmark over a "
       "moving window of daily returns, or with exponential weights (EWMA, λ 0.94).",
       params=[P_BENCH, P_WEIGHTS, P_WINDOW_EQUAL, P_PERIOD, P_LIMITS])
def bench_rolling_te(ctx: Context, params: dict) -> dict:
    b = ctx.benchmark(params)
    start, end, period = ctx.span(params)
    method, window, weights = _weights(params)
    data = benchmarks.rolling_te(b["procode"], window, start, end, method)
    traces = [_line(s["afp"], [[d, v * 100] for d, v in s["points"]], s["house"], short=short_afp(s["afp"]))
              for s in data["series"] if s["points"]]
    if not traces:
        raise BlockError(_too_short(method, window, period))
    rules, limits = _limits(params, data["fund"])
    return {"kind": "chart", "traces": traces, "y_title": "Tracking error (annualized)",
            "y_suffix": "%", "zero": True, "rules": rules,
            "subtitle": f"Fund {data['fund']} vs {b['display_name']} · {weights} · {period}",
            **_note(limits, _EWMA_NOTE if method == "ewma" else "")}


@block("bench.rolling_beta", "Benchmarks", "chart", "Ex-post beta history",
       "The beta of every AFP's fund to the benchmark over a moving window of daily "
       "returns, or with exponential weights (EWMA, λ 0.94): 1 moves with the benchmark, "
       "under 1 moves less.",
       params=[P_BENCH, P_WEIGHTS, P_WINDOW_EQUAL, P_PERIOD])
def bench_rolling_beta(ctx: Context, params: dict) -> dict:
    b = ctx.benchmark(params)
    start, end, period = ctx.span(params)
    method, window, weights = _weights(params)
    data = benchmarks.rolling_beta(b["procode"], window, start, end, method)
    traces = [_line(s["afp"], s["points"], s["house"], short=short_afp(s["afp"]))
              for s in data["series"] if s["points"]]
    if not traces:
        raise BlockError(_too_short(method, window, period))
    return {"kind": "chart", "traces": traces, "y_title": "Beta to the benchmark",
            "rules": [{"axis": "y", "at": 1.0, "label": "beta 1", "strong": False}],
            "subtitle": f"Fund {data['fund']} vs {b['display_name']} · {weights} · {period}",
            "note": "The slope of each fund's daily returns on the benchmark's, on the dates both quote."
                    + (f" {_EWMA_NOTE}" if method == "ewma" else "")}


def against_keys(params: dict) -> list[str]:
    """The references an alpha block is measured against, in the order
    given and without repeats; the benchmark when none is. PURE."""
    raw = str(params.get("against") or benchmarks.AGAINST_BENCHMARK)
    keys = list(dict.fromkeys(k.strip() for k in raw.split(",") if k.strip()))
    return keys or [benchmarks.AGAINST_BENCHMARK]


def _alphas(ctx: Context, params: dict) -> tuple[list[dict], int, str, str]:
    """The rolling alpha against each reference asked for: (the answers
    that have points, window, period, a note naming the references left
    out for lack of common history)."""
    b = ctx.benchmark(params)
    start, end, period = ctx.span(params)
    window = _window(params)
    found, lacking = [], []
    for key in against_keys(params):
        try:
            data = benchmarks.rolling_alpha(b["procode"], window, key, start, end)
        except ValueError as exc:
            raise BlockError(str(exc)) from None
        if data["points"]:
            found.append(data)
        else:
            lacking.append(data.get("reference") or key)
    if not found:
        raise BlockError(f"Not enough common history for a window of {window} days in {period}.")
    left_out = (f" Left out, without enough common history: {', '.join(lacking)}."
                if lacking else "")
    return found, window, period, left_out


def _reference(data: dict) -> dict:
    """What tells the drawing whose color a reference takes: the index's
    black, or an AFP's own."""
    if data["against"] == benchmarks.AGAINST_BENCHMARK:
        return {"benchmark": True}
    return {"color_of": data["against"]}


def _reference_short(data: dict) -> str:
    return (short_benchmark(data["fund"]) if data["against"] == benchmarks.AGAINST_BENCHMARK
            else short_afp(data["against"]))


def _sigma_rules(stats: dict, axis: str) -> list[dict]:
    if stats.get("mean") is None:
        return []
    steps = [-2, -1, 0, 1, 2] if stats.get("std") else [0]
    return [{"axis": axis, "at": (stats["mean"] + k * (stats.get("std") or 0)) * 100,
             "label": "mean" if k == 0 else f"{'+' if k > 0 else '-'}{abs(k)}σ",
             "strong": k == 0} for k in steps]


@block("bench.rolling_alpha", "Benchmarks", "chart", "Rolling alpha history",
       "The house fund's return over a moving window minus that of the benchmark and of "
       "any other AFP picked, one line each; against a single one, with its mean and "
       "standard deviations.",
       params=[P_BENCH, P_AGAINST, P_WINDOW, P_PERIOD])
def bench_rolling_alpha(ctx: Context, params: dict) -> dict:
    found, window, period, left_out = _alphas(ctx, params)
    several = len(found) > 1
    house = found[0]["house"]
    return {"kind": "chart",
            "traces": [_line(f"Alpha vs {d['reference']}",
                             [[day, v * 100] for day, v in d["points"]], not several,
                             short=(f"vs {_reference_short(d)}" if several
                                    else f"{short_afp(house)} vs {_reference_short(d)}"),
                             **_reference(d)) for d in found],
            # The mean and its standard deviations are one reference's: with
            # several lines they would not say whose.
            "rules": [] if several else _sigma_rules(found[0]["stats"], "y"), "zero": True,
            "y_title": f"Alpha over {window} days", "y_suffix": "%",
            "subtitle": f"{house} F{found[0]['fund']} vs {', '.join(d['reference'] for d in found)} · "
                        f"{window}-day window · {period}",
            "note": "Not annualized: what was won or lost in each window." + left_out}


@block("bench.alpha_distribution", "Benchmarks", "chart", "Rolling alpha distribution",
       "How the rolling alpha has been distributed over the period, and where the last "
       "figure stands in standard deviations; against several references, their "
       "distributions laid over each other.",
       params=[P_BENCH, P_AGAINST, P_WINDOW, P_PERIOD])
def bench_alpha_distribution(ctx: Context, params: dict) -> dict:
    found, window, period, left_out = _alphas(ctx, params)
    several = len(found) > 1
    rules = [] if several else _sigma_rules(found[0]["stats"], "x")
    for row, d in enumerate(found):
        s = d["stats"]
        where = "now" if s["z"] is None else f"now {fmt_sigma(s['z'])}"
        # `row` stacks the labels, so two last values close together do not
        # write over each other.
        rules.append({"axis": "x", "at": s["last"] * 100, "now": True, "row": row,
                      "label": f"{_reference_short(d)} {where}" if several else where,
                      **_reference(d)})
    out = {"kind": "chart",
           "traces": [{"name": f"vs {d['reference']}", "type": "histogram", "house": False,
                       "x": [v * 100 for _, v in d["points"]], "y": [], **_reference(d)}
                      for d in found],
           "rules": rules, "x_title": f"Alpha over {window} days", "x_suffix": "%",
           "y_title": "Dates",
           "subtitle": f"{found[0]['house']} F{found[0]['fund']} vs "
                       f"{', '.join(d['reference'] for d in found)} · {period}"
                       + ("" if several else f" · {found[0]['stats']['count']} dates")}
    if left_out:
        out["note"] = left_out.strip()
    return out


@block("bench.alpha_insight", "Benchmarks", "text", "Rolling alpha summary",
       "One sentence per reference: the current rolling alpha, how many standard "
       "deviations from its mean it stands and the share of dates at or below it.",
       params=[P_BENCH, P_AGAINST, P_WINDOW, P_PERIOD])
def bench_alpha_insight(ctx: Context, params: dict) -> dict:
    found, window, period, left_out = _alphas(ctx, params)

    def sentence(data: dict) -> str:
        s = data["stats"]
        where = "" if s["z"] is None else f", {fmt_sigma(s['z'])} from its mean"
        spread = "" if s["std"] is None else f", standard deviation {fmt_pct(s['std'])}"
        return (
            f"At {fmt_date(data['points'][-1][0])} the {window}-day alpha of {data['house']} "
            f"F{data['fund']} against {data['reference']} is {fmt_pct(s['last'], signed=True)}{where} "
            f"(mean {fmt_pct(s['mean'], signed=True)}{spread}): {fmt_pct(s['percentile'])} of the "
            f"{s['count']} dates of {period} were at or below it.")

    return {"kind": "text", "text": " ".join(sentence(d) for d in found) + left_out}


# ---- Risk --------------------------------------------------------------------

def _risk_view(params: dict) -> str:
    view = str(params.get("view") or "active")
    if view not in RISK_VIEWS:
        raise BlockError(f"'{view}' is not a view of the Risk screen.")
    return view


def _risk_name(fund: dict) -> str:
    return fund.get("display_name") or fund["procode"]


def _risk_subtitle(r: dict, *more) -> str:
    return " · ".join([f"{_risk_name(r['fund'])} vs {r['benchmark']['display_name']}",
                       f"weights of {fmt_date(r['base']['as_of'])}",
                       RISK_ESTIMATORS[r["estimator"]], *more])


def _risk_warnings(base: dict) -> str:
    """What the Risk screen warns about over its figures, as one text."""
    out = []
    if base.get("fx_missing"):
        out.append(f"No FX series for {', '.join(base['fx_missing'])}: that exposure carries "
                   f"no currency risk.")
    if base.get("stale"):
        out.append(f"Stale prices (over half the daily returns are zero): {', '.join(base['stale'])}.")
    if base.get("w_bench_sum") is not None and abs(base["w_bench_sum"] - 1) > 0.001:
        out.append(f"Benchmark weights sum to {fmt_pct(base['w_bench_sum'])}; rematerialize it.")
    return " ".join(out)


def _risk_figure(view: str, v, digits: int = 3) -> str:
    """A contribution or a total of a view: beta is a plain number, the
    rest annualized percent."""
    return fmt_plain(v, digits) if view == "beta" else fmt_pct(v, digits=digits)


_RISK_PARAMS = [P_PORTFOLIO, P_BENCH, P_ESTIMATOR]


@block("risk.summary", "Risk", "stats", "Ex-ante risk summary",
       "The fund's ex-ante tracking error against the benchmark at the control date, the same "
       "with the short-history names at zero volatility, its beta with the split of the "
       "tracking error it implies, its volatility, coverage and the NAV the model saw.",
       params=_RISK_PARAMS)
def risk_summary(ctx: Context, params: dict) -> dict:
    r = ctx.risk(params)
    base = r["base"]
    items = [
        {"label": "Tracking error", "value": fmt_pct(base.get("te"))},
        {"label": "Short history at zero vol", "value": fmt_pct(base.get("te_zero_vol"))},
        {"label": "Beta", "value": fmt_plain(base.get("beta"))},
        {"label": "TE · beta bet", "value": fmt_pct(base.get("te_beta"))},
        {"label": "TE · residual", "value": fmt_pct(base.get("te_residual"))},
        {"label": "Volatility (PEN)", "value": fmt_pct(base.get("vol"))},
        {"label": "Benchmark volatility", "value": fmt_pct(base.get("vol_bench"))},
        {"label": "Correlation", "value": fmt_plain(base.get("corr_bench"))},
        {"label": "Coverage", "value": fmt_pct(risk_coverage(base), digits=1)},
        {"label": "NAV in model", "value": fmt_pct(base.get("w_port_sum"), digits=1)},
    ]
    note = ("Annualized, from the weights of the date against the covariance of daily returns in "
            "PEN. The squares of the beta bet and the residual add to the tracking error's; "
            "coverage is the active weight on names with full history.")
    return {"kind": "stats", "items": items,
            "subtitle": _risk_subtitle(r, f"{base['n_days']} daily returns"),
            "note": " ".join(x for x in (note, _risk_warnings(base)) if x)}


def _risk_history(ctx: Context, params: dict) -> tuple[list[dict], dict, dict, str, str]:
    """The stored rolling history of the pair inside the period."""
    fund, bench = ctx.portfolio(params), ctx.benchmark(params)
    estimator, halflife = _estimator(params)
    start, end, period = ctx.span(params)
    try:
        rows = risk.series(fund["portfolio_id"], bench["procode"], halflife_days=halflife,
                           date_from=start, date_to=end)
    except (LookupError, ValueError) as exc:
        raise BlockError(str(exc)) from None
    if not rows:
        raise BlockError(f"No stored history for {_risk_name(fund)} vs {bench['display_name']} "
                         f"with this covariance in {period}: compute it in the Risk screen.")
    subtitle = " · ".join([f"{_risk_name(fund)} vs {bench['display_name']}", RISK_ESTIMATORS[estimator],
                           f"{period} · {fmt_date(rows[0]['date'])} to {fmt_date(rows[-1]['date'])}"])
    return rows, fund, bench, subtitle, period


def _stored(rows: list[dict], field: str, what: str) -> list[dict]:
    """The dates that carry a measure: rows stored before its column
    existed have none until their range is recomputed."""
    found = [h for h in rows if h.get(field) is not None]
    if not found:
        raise BlockError(f"{what} is not stored for these dates yet: compute the history "
                         f"again in the Risk screen.")
    return found


_RISK_HISTORY_PARAMS = [P_PORTFOLIO, P_BENCH, P_ESTIMATOR, P_PERIOD]


@block("risk.te_history", "Risk", "chart", "Ex-ante tracking error history",
       "The stored history of the fund's ex-ante tracking error against the benchmark: the "
       "weights of each date, the window ending on it.", params=[*_RISK_HISTORY_PARAMS, P_LIMITS])
def risk_te_history(ctx: Context, params: dict) -> dict:
    rows, fund, _, subtitle, _ = _risk_history(ctx, params)
    te = _stored(rows, "te", "The tracking error")
    rules, limits = _limits(params, fund_type(fund))
    return {"kind": "chart", "subtitle": subtitle,
            "traces": [_line("Tracking error", [[h["date"], h["te"] * 100] for h in te], True, short="TE")],
            "y_title": "Tracking error (annualized)", "y_suffix": "%", "rules": rules, **_note(limits)}


@block("risk.vol_history", "Risk", "chart", "Ex-ante volatility history",
       "The stored history of the fund's ex-ante volatility in PEN next to the benchmark's, "
       "from the same covariance as the tracking error.", params=_RISK_HISTORY_PARAMS)
def risk_vol_history(ctx: Context, params: dict) -> dict:
    rows, fund, bench, subtitle, _ = _risk_history(ctx, params)
    found = _stored(rows, "vol", "Volatility")
    traces = [_line(_risk_name(fund), [[h["date"], h["vol"] * 100] for h in found], True, short="Fund")]
    both = [h for h in found if h.get("vol_bench") is not None]
    if both:
        traces.append(_line(bench["display_name"], [[h["date"], h["vol_bench"] * 100] for h in both],
                            benchmark=True, short=short_benchmark(bench.get("fund"))))
    return {"kind": "chart", "subtitle": subtitle, "traces": traces,
            "y_title": "Volatility (annualized, PEN)", "y_suffix": "%",
            "note": "Absolute risk, not against the benchmark. Stale prices understate it."}


@block("risk.beta_history", "Risk", "chart", "Ex-ante beta history",
       "The stored history of the fund's ex-ante beta to the benchmark: 1 moves with the "
       "benchmark, under 1 moves less.", params=_RISK_HISTORY_PARAMS)
def risk_beta_history(ctx: Context, params: dict) -> dict:
    rows, _, _, subtitle, _ = _risk_history(ctx, params)
    found = _stored(rows, "beta", "Beta")
    return {"kind": "chart", "subtitle": subtitle,
            "traces": [_line("Beta", [[h["date"], h["beta"]] for h in found], True, short="Beta")],
            "y_title": "Beta to the benchmark",
            "rules": [{"axis": "y", "at": 1.0, "label": "beta 1", "strong": False}]}


def _ante_and_post(ctx: Context, params: dict, field: str, what: str, rolling, scale: float) -> dict:
    """
    The fund's stored ex-ante history of one measure and the ex-post
    (rolling) one against the same benchmark, in one chart. A side that
    cannot be read is left out and the note says why; without both, the
    block is an error. `field`: the measure in the stored rows; `rolling`:
    the Benchmarks service that gives the ex-post lines. Returns {"traces",
    "subtitle", "said", "type"}; `type` is the fund type both sides are of,
    None when they differ or it is not known.
    """
    bench = ctx.benchmark(params)
    start, end, period = ctx.span(params)
    estimator, _ = _estimator(params)
    method, window, weights = _weights(params)
    whose = str(params.get("ex_post_of") or "house")
    if whose not in ("house", "all"):
        raise BlockError("Ex-post of is Our fund or Every AFP.")
    traces, lacking, fund, kind = [], [], None, None

    try:
        rows, fund, *_ = _risk_history(ctx, params)
        stored = _stored(rows, field, what)
        kind = fund_type(fund)
        # The estimate in a neutral gray, finely dotted and of normal weight:
        # in the fund's own color it was the realized line again, dashed.
        # The color stays with what the returns did.
        traces.append(_line(f"Ex-ante · {_risk_name(fund)}", [[h["date"], h[field] * scale] for h in stored],
                            short="Ex-ante", dash="dot", estimate=True))
    except BlockError as exc:
        lacking.append(f"Ex-ante not drawn: {exc}")

    data = rolling(bench["procode"], window, start, end, method)
    lines = [s for s in data["series"] if s["points"] and (whose == "all" or s["house"])]
    for s in lines:
        traces.append(_line(f"Ex-post · {s['afp']} F{data['fund']}", [[d, v * scale] for d, v in s["points"]],
                            s["house"], color_of=s["afp"],
                            short="Ex-post" if whose == "house" else short_afp(s["afp"])))
    if not lines:
        lacking.append("Ex-post not drawn: " + (
            f"{bench['display_name']} is not assigned to a fund." if data["fund"] is None
            else _too_short(method, window, period)))
    if not traces:
        raise BlockError(" ".join(lacking))

    differ = kind is not None and data["fund"] is not None and kind != data["fund"]
    if differ:
        lacking.append(f"The two sides are of different funds: {_risk_name(fund)} and Fund {data['fund']}.")
    return {"traces": traces,
            "type": None if differ else (data["fund"] if kind is None else kind),
            "said": " ".join(["Ex-ante (gray, dotted): the risk of the portfolio held at each date. "
                              "Ex-post (solid, in the fund's color): what the fund's returns realized.",
                              *lacking]),
            "subtitle": f"{_risk_name(fund) if fund else 'Fund ' + str(data['fund'])} vs {bench['display_name']}"
                        f" · ex-ante {RISK_ESTIMATORS[estimator]} · ex-post {weights} · {period}"}


_ANTE_AND_POST_PARAMS = [P_PORTFOLIO, P_BENCH, P_ESTIMATOR, P_WEIGHTS, P_WINDOW_EQUAL, P_EX_POST_OF, P_PERIOD]


@block("risk.te_ante_post", "Risk", "chart", "Ex-ante and ex-post tracking error history",
       "The fund's stored ex-ante tracking error next to the ex-post one of its daily returns, "
       "against the same benchmark; the ex-post of every AFP can be drawn too.",
       params=[*_ANTE_AND_POST_PARAMS, P_LIMITS])
def risk_te_ante_post(ctx: Context, params: dict) -> dict:
    both = _ante_and_post(ctx, params, "te", "The tracking error", benchmarks.rolling_te, 100)
    rules, limits = _limits(params, both["type"])
    return {"kind": "chart", "subtitle": both["subtitle"], "traces": both["traces"], "rules": rules,
            "y_title": "Tracking error (annualized)", "y_suffix": "%", "zero": True,
            **_note(limits, both["said"])}


@block("risk.beta_ante_post", "Risk", "chart", "Ex-ante and ex-post beta history",
       "The fund's stored ex-ante beta next to the ex-post one of its daily returns, against "
       "the same benchmark; the ex-post of every AFP can be drawn too.",
       params=_ANTE_AND_POST_PARAMS)
def risk_beta_ante_post(ctx: Context, params: dict) -> dict:
    both = _ante_and_post(ctx, params, "beta", "Beta", benchmarks.rolling_beta, 1)
    # A solid rule: dotted and gray it was a second ex-ante line, and the
    # ex-ante beta runs right along it.
    return {"kind": "chart", "subtitle": both["subtitle"], "traces": both["traces"],
            "y_title": "Beta to the benchmark",
            "rules": [{"axis": "y", "at": 1.0, "label": "beta 1", "strong": True}],
            **_note(both["said"])}


@block("risk.contributors", "Risk", "chart", "Ex-ante risk contributors",
       "The largest contributors to the fund's ex-ante tracking error (on active weights or "
       "versus the benchmark), to its beta or to its volatility, at the control date.",
       params=[*_RISK_PARAMS, P_RISK_VIEW, P_TOP])
def risk_contributors(ctx: Context, params: dict) -> dict:
    view, top = _risk_view(params), _top(params)
    r = ctx.risk(params)
    spec, base = RISK_VIEWS[view], r["base"]
    rows = risk_rows(base, view)
    if not rows:
        raise BlockError("The model saw no asset at this date.")
    shown = rows[:top]
    unit = 1 if view == "beta" else 100
    total = base.get(spec["total"])
    return {"kind": "chart",
            "subtitle": _risk_subtitle(r, f"{spec['title']} · total {_risk_figure(view, total)}"),
            "traces": [{"type": "bar", "name": "Contribution",
                        "labels": [x["name"] for x in shown],
                        "values": [x["contribution"] * unit for x in shown],
                        "texts": [_risk_figure(view, x["contribution"]) for x in shown]}],
            "x_title": "Beta contribution" if view == "beta" else "Contribution (annualized)",
            "x_suffix": "" if view == "beta" else "%", "zero": True,
            "note": f"The {len(shown)} largest of {len(rows)} lines, by absolute size. Over all "
                    f"of them the contributions sum to the fund's {spec['of']}."}


@block("risk.detail", "Risk", "table", "Ex-ante risk detail",
       "The detail table of the Risk screen for one view - weights of the fund and of the "
       "benchmark, the active weight, what the view measures per asset and its contribution - "
       "for the largest contributors, with the rest in one line and the total.",
       params=[*_RISK_PARAMS, P_RISK_VIEW, P_TOP])
def risk_detail(ctx: Context, params: dict) -> dict:
    view, top = _risk_view(params), _top(params)
    r = ctx.risk(params)
    spec, base = RISK_VIEWS[view], r["base"]
    rows = risk_rows(base, view)
    if not rows:
        raise BlockError("The model saw no asset at this date.")
    extra = {"bench": [("Asset TE", lambda x: fmt_pct(x.get("asset_te"))),
                       ("Standalone TE", lambda x: fmt_pct(x.get("standalone"), digits=3)),
                       ("Corr", lambda x: fmt_plain(x.get("corr")))],
             "beta": [("Asset beta", lambda x: fmt_plain(x.get("beta_bench")))],
             "vol": [("Asset vol", lambda x: fmt_pct(x.get("asset_vol"))),
                     ("Standalone vol", lambda x: fmt_pct(x.get("vol_standalone"), digits=3))],
             }.get(view, [])
    columns = ([{"label": "Asset", "align": "left", "wide": True}, {"label": "Kind", "align": "left"},
                {"label": "History", "align": "left"}, {"label": "Fund"}, {"label": "Bench"},
                {"label": "Active"}] + [{"label": label} for label, _ in extra]
               + [{"label": {"beta": "Beta contribution", "vol": "Vol contribution"}.get(view, "Contribution")},
                  {"label": f"Share of {'TE' if spec['total'] == 'te' else spec['of']}"}])

    def line(cells: list, bold: bool = False) -> dict:
        return {"cells": cells, "tones": [None] * len(columns), "bold": bold}

    def cells_of(x: dict) -> list:
        return ([x["name"], x.get("kind") or "", x.get("tier") or "", fmt_pct(x.get("w_port")),
                 fmt_pct(x.get("w_bench")), fmt_pct(x.get("active"), signed=True)]
                + [fn(x) for _, fn in extra]
                + [_risk_figure(view, x["contribution"]), fmt_pct(x.get("share"), digits=1)])

    def total_of(items: list[dict], field: str):
        found = [x[field] for x in items if x.get(field) is not None]
        return sum(found) if found else None

    out = [line(cells_of(x)) for x in rows[:top]]
    rest = rows[top:]
    if rest:
        out.append(line(
            [f"Other ({len(rest)} lines)", "", "", fmt_pct(total_of(rest, "w_port")),
             fmt_pct(total_of(rest, "w_bench")), fmt_pct(total_of(rest, "active"), signed=True)]
            + [""] * len(extra)
            + [_risk_figure(view, total_of(rest, "contribution")),
               fmt_pct(total_of(rest, "share"), digits=1)]))
    total = base.get(spec["total"])
    out.append(line(["Total", "", "", "", "", ""] + [""] * len(extra)
                    + [_risk_figure(view, total), "-" if total is None else fmt_pct(1.0, digits=1)],
                    bold=True))
    notes = {
        "active": "Contributions on active weights: benchmark legs are rows of their own.",
        "bench": "Each holding against the whole benchmark. Asset TE: tracking error of 100% in "
                 "the asset. Standalone TE: weight × asset TE. Contribution = standalone × "
                 "correlation with the fund's active return, signed by the weight.",
        "beta": "Asset beta: sensitivity of the asset's PEN return to the benchmark's. Beta "
                "contribution = fund weight × asset beta.",
        "vol": "Absolute risk of the fund in PEN. Asset vol: volatility of 100% in the asset. "
               "Standalone vol: weight × asset vol. Stale prices understate these numbers.",
    }
    return {"kind": "table", "columns": columns, "rows": out,
            "subtitle": _risk_subtitle(r, spec["title"]),
            "note": f"{notes[view]} The contribution column sums to the fund's {spec['of']}; "
                    f"lines ordered by the absolute size of their contribution."}


# ---- Text --------------------------------------------------------------------

@block("text.heading", "Text", "heading", "Section heading",
       "A heading that opens a section of the sheet.", params=[P_TEXT])
def text_heading(ctx: Context, params: dict) -> dict:
    return {"kind": "heading", "text": str(params.get("text") or "").strip() or "Section"}


@block("text.note", "Text", "text", "Commentary",
       "Free text written by the team: the view, the explanation of the month, a caveat.",
       params=[P_TEXT])
def text_note(ctx: Context, params: dict) -> dict:
    text = str(params.get("text") or "").strip()
    if not text:
        raise BlockError("Write the commentary in the block's text field.")
    return {"kind": "text", "text": text}


# ---- Render ------------------------------------------------------------------

def declared_fund(fund) -> int:
    """
    The fund type a sheet or a template names, if the registry declares
    it; ValueError lists the ones there are. The readers underneath fall
    back to the first fund for one they do not know (spp.series), so a
    sheet for a fund that does not exist would print another fund's
    figures under its own heading.
    """
    funds = afps.funds()
    if not isinstance(fund, int) or isinstance(fund, bool) or fund not in funds:
        raise ValueError(
            f"The fund is a fund type number, one of {', '.join(str(f) for f in funds)}.")
    return fund


def render(sheet: dict) -> dict:
    """
    Runs every block of a sheet at one fund type and one control date.
    `sheet`: {"fund", "date" (optional), "blocks": [{"key", "title", "params"}]}.
    A block that cannot be drawn comes back as {"kind": "error", "error"}.
    """
    fund = sheet.get("fund")
    if fund is None:
        raise ValueError("Choose the fund type of the sheet.")
    ctx = Context(declared_fund(fund), sheet.get("date") or None)
    out = []
    for item in sheet.get("blocks") or []:
        spec = CATALOG.get(item.get("key"))
        title = (item.get("title") or "").strip() or (spec["title"] if spec else item.get("key"))
        base = {"key": item.get("key"), "title": title,
                **layout_of(item, spec["kind"] if spec else None)}
        if spec is None:
            out.append({**base, "kind": "error",
                        "error": f"The block '{item.get('key')}' is not in the catalog any more."})
            continue
        try:
            out.append({**base, **spec["fn"](ctx, item.get("params") or {})})
        except BlockError as exc:
            out.append({**base, "kind": "error", "error": str(exc)})
        except (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable) as exc:
            # The code was updated and the schema was not (a block reads a
            # column a newer version added): say what to run, as the API does.
            logger.error(f"factsheet block {item.get('key')}: schema behind the code - {exc}")
            out.append({**base, "kind": "error",
                        "error": "The database is behind this version of the code. Run "
                                 "scripts\\Crear base.bat - it only adds what is missing and "
                                 "deletes nothing - then try again."})
        except Exception as exc:                      # one block never takes the sheet with it
            logger.exception(f"factsheet block {item.get('key')} failed")
            out.append({**base, "kind": "error", "error": f"This block could not be computed ({exc})."})
    try:
        control = str(ctx.control)
    except BlockError:
        control = None
    return {"fund": ctx.fund, "control": control, "house": ctx.house, "blocks": out}


# ---- Templates ---------------------------------------------------------------

def validate_template(payload: dict) -> dict:
    """The template as it will be stored; ValueError names what is wrong.
    Reads no database: the fund types come from the AFP registry."""
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("The factsheet needs a name.")
    if len(name) > 120:
        raise ValueError("The name is too long (120 characters at most).")
    fund = payload.get("fund")
    if fund is not None:
        declared_fund(fund)
    blocks = payload.get("blocks") or []
    if len(blocks) > MAX_BLOCKS:
        raise ValueError(f"A factsheet holds {MAX_BLOCKS} blocks at most.")
    clean = []
    for i, item in enumerate(blocks, start=1):
        spec = CATALOG.get(item.get("key"))
        if spec is None:
            raise ValueError(f"Block {i}: '{item.get('key')}' is not in the catalog.")
        allowed = {p["key"] for p in spec["params"]}
        params = {k: v for k, v in (item.get("params") or {}).items()
                  if k in allowed and v not in (None, "")}
        for k, v in params.items():
            if not isinstance(v, (str, int, float)) or isinstance(v, bool):
                raise ValueError(f"Block {i}: '{k}' is not a plain value.")
            if isinstance(v, str) and len(v) > MAX_TEXT:
                raise ValueError(f"Block {i}: the text is too long ({MAX_TEXT} characters at most).")
        for field, known in (("width", WIDTHS), ("height", HEIGHTS)):
            if item.get(field) not in (None, "") and item[field] not in known:
                raise ValueError(f"Block {i}: '{item[field]}' is not a {field} "
                                 f"({', '.join(known)}).")
        clean.append({"key": spec["key"], "title": (item.get("title") or "").strip()[:160],
                      "params": params, **layout_of(item, spec["kind"])})
    orientation = (payload.get("settings") or {}).get("orientation") or "portrait"
    if orientation not in ORIENTATIONS:
        raise ValueError(f"The orientation is {' or '.join(ORIENTATIONS)}.")
    return {"name": name, "team": (payload.get("team") or "").strip()[:80],
            "description": (payload.get("description") or "").strip()[:400],
            "fund": fund, "settings": {"orientation": orientation}, "blocks": clean}


_COLUMNS = "template_id, name, team, description, fund, settings, blocks, created_at, updated_at"


def _row(r: dict) -> dict:
    return {**r, "created_at": r["created_at"].isoformat(timespec="seconds"),
            "updated_at": r["updated_at"].isoformat(timespec="seconds")}


def list_templates() -> list[dict]:
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT {_COLUMNS} FROM factsheet_template ORDER BY team, name")
        return [_row(r) for r in cur.fetchall()]


def get_template(template_id: int) -> dict | None:
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT {_COLUMNS} FROM factsheet_template WHERE template_id = %s", (template_id,))
        r = cur.fetchone()
        return _row(r) if r else None


def _taken(cur, t: dict, template_id=None) -> None:
    cur.execute("SELECT template_id FROM factsheet_template WHERE team = %s AND name = %s",
                (t["team"], t["name"]))
    r = cur.fetchone()
    if r and r["template_id"] != template_id:
        who = f" of {t['team']}" if t["team"] else ""
        raise ValueError(f"There is already a factsheet{who} called '{t['name']}'.")


def create_template(payload: dict) -> dict:
    t = validate_template(payload)
    with get_connection() as conn:
        cur = conn.cursor()
        _taken(cur, t)
        cur.execute(
            f"""
            INSERT INTO factsheet_template (name, team, description, fund, settings, blocks)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING {_COLUMNS}
            """, (t["name"], t["team"], t["description"], t["fund"],
                  Jsonb(t["settings"]), Jsonb(t["blocks"])))
        row = cur.fetchone()
        conn.commit()
        return _row(row)


def update_template(template_id: int, payload: dict) -> dict | None:
    t = validate_template(payload)
    with get_connection() as conn:
        cur = conn.cursor()
        _taken(cur, t, template_id)
        cur.execute(
            f"""
            UPDATE factsheet_template
            SET name = %s, team = %s, description = %s, fund = %s, settings = %s, blocks = %s,
                updated_at = now()
            WHERE template_id = %s
            RETURNING {_COLUMNS}
            """, (t["name"], t["team"], t["description"], t["fund"],
                  Jsonb(t["settings"]), Jsonb(t["blocks"]), template_id))
        row = cur.fetchone()
        conn.commit()
        return _row(row) if row else None


def delete_template(template_id: int) -> bool:
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM factsheet_template WHERE template_id = %s", (template_id,))
        removed = cur.rowcount > 0
        conn.commit()
        return removed
