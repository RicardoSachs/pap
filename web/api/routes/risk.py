# web/api/routes/risk.py
# ---------------------------------------------------------------------------
# /api/risk : the Risk module. Today one measure, the ex-ante tracking error
# of a fund against a benchmark:
#
#   GET  /tracking-error           one date: TE and per-asset contributions
#   POST /tracking-error/what-if   the same with weight changes on top (the
#                                  calculator); reads only, nothing is saved
#   GET  /tracking-error/series    the stored rolling history
#   POST /tracking-error/series    recompute that history in the shared
#                                  background task (follow /api/tasks/current)
#
# The fund is a portfolio_id (the dashboards' global selector), the benchmark
# a procode (as in /api/benchmarks).
# ---------------------------------------------------------------------------
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from src.pipelines.analytics.tracking_error.run import FREQUENCIES, WINDOW_DAYS
from web.api.routes._spp_common import iso_date
from web.api.services import risk as svc
from web.api.services import task_slot as task

router = APIRouter(prefix="/api/risk", tags=["risk"])

_WINDOW = dict(ge=60, le=2520)


class WhatIfIn(BaseModel):
    portfolio_id: int
    benchmark: str
    date: str | None = None
    window_days: int = Field(WINDOW_DAYS, **_WINDOW)
    halflife_days: float | None = Field(None, gt=0)
    # {asset key: weight change as a fraction of NAV}. A trade is two
    # entries: the asset and the line that funds it.
    deltas: dict[str, float]


class SeriesIn(BaseModel):
    portfolio_id: int
    benchmark: str
    date_from: str
    date_to: str
    freq: str = "weekly"
    window_days: int = Field(WINDOW_DAYS, **_WINDOW)
    halflife_days: float | None = Field(None, gt=0)


def _day(raw, default: date | None = None) -> date | None:
    parsed = iso_date(raw)
    return date.fromisoformat(parsed) if parsed else default


def _call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/tracking-error")
def get_tracking_error(
    portfolio_id: int,
    benchmark: str,
    as_of: str | None = Query(None, alias="date"),
    window_days: int = Query(WINDOW_DAYS, **_WINDOW),
    halflife_days: float | None = Query(None, gt=0),
) -> dict:
    return _call(svc.tracking_error, portfolio_id, benchmark,
                 _day(as_of, date.today()), window_days, halflife_days)


@router.post("/tracking-error/what-if")
def post_what_if(body: WhatIfIn) -> dict:
    return _call(svc.tracking_error, body.portfolio_id, body.benchmark,
                 _day(body.date, date.today()), body.window_days,
                 body.halflife_days, deltas=body.deltas)


@router.get("/tracking-error/series")
def get_series(
    portfolio_id: int,
    benchmark: str,
    window_days: int = Query(WINDOW_DAYS, **_WINDOW),
    halflife_days: float | None = Query(None, gt=0),
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
) -> dict:
    return {"series": _call(svc.series, portfolio_id, benchmark, window_days,
                            halflife_days, _day(date_from), _day(date_to))}


@router.post("/tracking-error/series")
def post_series(body: SeriesIn) -> dict:
    """Recomputes the stored history of the pair in the background task."""
    start, end = _day(body.date_from), _day(body.date_to)
    if start is None or end is None or start > end:
        raise HTTPException(status_code=400, detail="Give a valid from/to date range.")
    if body.freq not in FREQUENCIES:
        raise HTTPException(status_code=400,
                            detail=f"freq must be one of {', '.join(FREQUENCIES)}.")
    procode = _call(svc.fund_procode, body.portfolio_id, body.benchmark)
    action = f"tracking error history of {procode} vs {body.benchmark} ({body.freq})"
    try:
        task.launch(action, task.with_log(
            svc.compute_series, portfolio=procode, benchmark=body.benchmark,
            start=start, end=end, freq=body.freq,
            window_days=body.window_days, halflife_days=body.halflife_days))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"ok": True, "action": action}
