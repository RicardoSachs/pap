# src/pipelines/prices/lva/run.py
# ---------------------------------------------------------------
# Orchestration for the LVA fixed income indices. No argparse here -
# scripts/run_lva.py owns the CLI.
#
# Entry points:
#   run(run_date)          one day: read the raw CSV, stage, load facts.
#                          Returns run_date, or None when there was
#                          nothing to load (no file, or no fact rows).
#   run_range(start, end)  every day in the range that has a raw CSV on
#                          disk. The backfill path, and what to re-run
#                          after adding a ticker to the universe.
#   run_history(path)      the SpreadsheetML history exports (one file
#                          or a folder, default data/raw/lva/historicos).
#   run_scheduled()        body of the scheduler job acquire_lva: scrape
#                          the previous Lima business day if its file is
#                          not on disk yet, then run(). A polling job:
#                          None keeps the day open for the next slot.
#
# Universe: config/pipelines.yaml -> prices.lva.tickers. It is a short
# closed list, NOT discovered from the file (the LVA table lists every
# index LVA calculates), so there is no backfill-pending dance:
# ensure_registered() creates the entities and their series as 'active'
# on every run, like the SPP valor cuota feed does.
#
# Everything is idempotent: staging replaces the dates it brings and
# facts are upserted, so re-running a day restates it.
# ---------------------------------------------------------------

import logging
from datetime import date
from pathlib import Path

import pandas as pd

from src.db.connection import get_connection
from src.db.queries import (
    get_active_series,
    get_or_create_entity_id,
    update_series_run_metadata,
)
from src.pipelines.prices.lva.extract import load_stg, read_daily, read_history
from src.pipelines.prices.lva.loader import load_facts
from src.pipelines.prices.lva.transform import (
    FACT_FIELD_MAP,
    SOURCE_LVA,
    procode,
    transform,
)
from src.shared.config_loader import load_pipelines
from src.shared.paths import RAW_DIR

logger = logging.getLogger(__name__)

HISTORY_DIR = RAW_DIR / "lva" / "historicos"

# First date the LVA portal serves (src/scrapers/lva.py).
DEFAULT_START = date(2007, 8, 1)


def tickers() -> list[str]:
    return list(load_pipelines()["pipelines"]["prices"]["lva"]["tickers"])


def ensure_registered(names: dict[str, str] | None = None) -> int:
    """
    Idempotently registers every configured index and its series as
    'active'. `names`: ticker -> LVA's name for it, used only when the
    entity is created. Returns the number of new series.
    """
    names = names or {}
    inserted = 0
    with get_connection() as conn:
        cur = conn.cursor()
        for ticker in tickers():
            entity_id = get_or_create_entity_id(
                conn, procode(ticker), "index", names.get(ticker))
            for field in FACT_FIELD_MAP.values():
                cur.execute(
                    """
                    INSERT INTO series_registry (
                        entity_id, field, domain, source, frequency,
                        default_start_date, status
                    ) VALUES (%s, %s, 'prices', %s, 'daily', %s, 'active')
                    ON CONFLICT (entity_id, field, source) DO NOTHING
                    """,
                    (entity_id, field, SOURCE_LVA, DEFAULT_START),
                )
                inserted += cur.rowcount
    if inserted:
        logger.info(f"lva: {inserted} new series registered.")
    return inserted


def _load(stg_df: pd.DataFrame) -> pd.DataFrame:
    """Shared tail of every entry point: register, stage, transform,
    load, stamp the registry. Returns the fact rows."""
    ensure_registered(dict(zip(stg_df["ticker"], stg_df["nombre"])))

    # Staging in its own transaction: a fact failure must not discard it.
    with get_connection() as conn:
        load_stg(conn, stg_df)

    with get_connection() as conn:
        series = get_active_series(
            conn, domain="prices", source=SOURCE_LVA, frequency="daily")

    facts_df = transform(stg_df, series)
    if facts_df.empty:
        missing = sorted(set(tickers()) - set(stg_df["ticker"]))
        logger.warning(f"lva: no fact rows. Configured tickers not in the file: {missing}")
        return facts_df

    with get_connection() as conn:
        load_facts(conn, facts_df)
        for sid, group in facts_df.groupby("series_id"):
            update_series_run_metadata(conn, int(sid), "success", group["date"].max())
    return facts_df


def run(run_date: date | None = None) -> date | None:
    from src.calendars.calendar_xlim import prev_business_day

    run_date = run_date or prev_business_day(date.today())
    logger.info(f"=== prices/lva | run_date={run_date} ===")

    stg_df = read_daily(run_date)
    if stg_df.empty or _load(stg_df).empty:
        return None
    logger.info("=== prices/lva complete ===")
    return run_date


def run_range(start_date: date, end_date: date) -> list[date]:
    """Runs every day in [start, end] whose raw CSV is on disk. Driven
    by the files, not by a calendar: whatever was downloaded is loaded."""
    from src.scrapers.lva import daily_path

    loaded = []
    for ts in pd.date_range(start_date, end_date):
        day = ts.date()
        if daily_path(day).exists() and run(day):
            loaded.append(day)
    logger.info(f"lva range {start_date}..{end_date}: {len(loaded)} days loaded.")
    return loaded


def run_history(path: Path | None = None) -> dict:
    """Loads SpreadsheetML history exports: one file, or every file in
    a folder."""
    path = Path(path or HISTORY_DIR)
    files = sorted(p for p in path.iterdir() if p.is_file()) if path.is_dir() else [path]
    if not files:
        raise FileNotFoundError(f"No history files in {path}.")
    logger.info(f"=== prices/lva | history | {len(files)} file(s) from {path} ===")

    stg_df = pd.concat([read_history(f) for f in files], ignore_index=True)
    # Two exports can overlap; staging keys on (ticker, date, loaded_at).
    stg_df = stg_df.drop_duplicates(subset=["ticker", "date"], keep="last")
    if stg_df.empty:
        raise ValueError(f"The history files in {path} brought no rows.")

    facts_df = _load(stg_df)
    result = {"files": len(files), "staged": len(stg_df), "facts": len(facts_df)}
    logger.info(f"=== prices/lva history complete: {result} ===")
    return result


def run_scheduled() -> date | None:
    """
    Body of the scheduler job acquire_lva. LVA's publication hour is
    not known, so the job polls: a slot that finds the day unpublished
    returns None and the next one tries again; once a slot returns the
    date, the scheduler skips the rest.
    """
    from src.calendars.calendar_xlim import prev_business_day
    from src.configs.machine_config import assert_scraper
    from src.scrapers.lva import daily_path, download_day

    run_date = prev_business_day(date.today())
    if not daily_path(run_date).exists():
        assert_scraper()
        # ponytail: download_day returns False for "not published yet" and
        # for a failed login alike, so a broken scrape shows in job_runs as
        # slots without a run_date, never as an error. Make download_day
        # raise on real failures if that turns out to hide outages.
        if not download_day(run_date):
            logger.info(f"lva: {run_date} not downloaded; the next slot retries.")
            return None
    return run(run_date)
