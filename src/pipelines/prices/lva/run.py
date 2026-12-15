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
#   run_backfill(...)      a range, DOWNLOADING what is not on disk: the
#                          days missing between two dates (or since the
#                          last date loaded) are scraped in sessions of a
#                          few weeks and each stretch is loaded as soon as
#                          it is down. Resumable: a day on disk is never
#                          asked for again, and neither is a day the
#                          calendar of the portal has greyed out, which is
#                          written down in data/raw/lva/no_table.txt.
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
from datetime import date, timedelta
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

# Business days scraped per browser session in a backfill. A session logs
# in once; ending it every few weeks keeps a long backfill from riding one
# login for hours, and loads each stretch before the next one starts.
BACKFILL_CHUNK_DAYS = 40
# A session where at least this many days FAILED and none came down is a
# broken login or a changed page: the backfill stops there. Days the portal
# has greyed out in its calendar are not failures and do not count.
BACKFILL_EMPTY_SESSION = 5

# The weekdays the portal showed no table for, one ISO date per line, so a
# backfill does not ask for the same closed days on every run. Only days older
# than NO_TABLE_SETTLE_DAYS are written down: a recent one may simply not be
# published yet. Delete the file (or a line) to have them asked for again.
NO_TABLE_FILE = RAW_DIR / "lva" / "no_table.txt"
NO_TABLE_SETTLE_DAYS = 7


def known_no_table() -> set[date]:
    """The days already known to have no table at the portal."""
    if not NO_TABLE_FILE.exists():
        return set()
    out = set()
    for line in NO_TABLE_FILE.read_text(encoding="utf-8").splitlines():
        try:
            out.add(date.fromisoformat(line.strip()))
        except ValueError:
            continue
    return out


def remember_no_table(days, today: date | None = None) -> int:
    """Writes down the days the portal had no table for, once they are old
    enough to be settled. Returns how many were new."""
    today = today or date.today()
    settled = {d for d in days if (today - d).days > NO_TABLE_SETTLE_DAYS}
    known = known_no_table()
    new = settled - known
    if new:
        NO_TABLE_FILE.parent.mkdir(parents=True, exist_ok=True)
        NO_TABLE_FILE.write_text(
            "".join(f"{d.isoformat()}\n" for d in sorted(known | new)), encoding="utf-8")
    return len(new)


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


def _refresh_benchmarks() -> None:
    """The indices built on the LVA series follow their prices."""
    from src.pipelines.analytics.benchmark.run import refresh_for_sources
    refresh_for_sources(SOURCE_LVA)


def run(run_date: date | None = None) -> date | None:
    loaded = _run_day(run_date)
    if loaded:
        _refresh_benchmarks()
    return loaded


def _run_day(run_date: date | None = None) -> date | None:
    """One day without refreshing the benchmarks: a range does it once."""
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
        if daily_path(day).exists() and _run_day(day):
            loaded.append(day)
    if loaded:
        _refresh_benchmarks()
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
    if not facts_df.empty:
        _refresh_benchmarks()
    result = {"files": len(files), "staged": len(stg_df), "facts": len(facts_df)}
    logger.info(f"=== prices/lva history complete: {result} ===")
    return result


def last_loaded_date() -> date | None:
    """The latest date fact_prices holds for an LVA series; None when the
    feed has never been loaded. It is the maximum over EVERY series: one
    ticker whose history export reaches later than the daily files moves
    it past days the others still lack, so a backfill that continues from
    here skips them. `--start` covers that case."""
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT MAX(p.date) AS last
            FROM fact_prices p
            JOIN series_registry s ON s.series_id = p.series_id
            WHERE s.source = %s
            """, (SOURCE_LVA,))
        return cur.fetchone()["last"]


def plan_range(start_date: date, end_date: date, on_disk, no_table=frozenset()) -> dict:
    """
    What a range needs: its weekdays (the days the scraper asks the portal
    for), split into those whose raw file is on disk, those the portal is
    known to have no table for, and those missing.
    PURE: `on_disk` says whether a date has its file.
    """
    start_date = max(start_date, DEFAULT_START)
    eligible = [ts.date() for ts in pd.bdate_range(start_date, end_date)]
    have = [d for d in eligible if on_disk(d)]
    closed = [d for d in eligible if d in no_table and not on_disk(d)]
    return {"start": start_date, "end": end_date, "eligible": eligible, "on_disk": have,
            "no_table": closed,
            "missing": [d for d in eligible if not on_disk(d) and d not in no_table]}


def chunks(dates: list[date], size: int) -> list[list[date]]:
    """Consecutive stretches of at most `size` dates. PURE."""
    return [dates[i:i + size] for i in range(0, len(dates), size)]


def run_backfill(start_date: date | None = None, end_date: date | None = None,
                 download: bool = True, dry_run: bool = False,
                 chunk_days: int = BACKFILL_CHUNK_DAYS,
                 timeout_seconds: int = 10, pause_seconds: float = 1.0) -> dict:
    """
    Brings a range up to date: downloads the days that are not on disk
    (unless download=False) and loads every day of the range that is.

    Without a start it continues from the day after the last date loaded;
    a feed that was never loaded needs one, so that nobody starts nineteen
    years of scraping by leaving an argument out. Without an end it stops
    at the previous Lima business day.

    The missing days are scraped in sessions of `chunk_days`, and the
    stretch each session covers is loaded before the next one starts: an
    interrupted backfill keeps what it brought, and running it again
    resumes where it stopped. A weekday the portal has no table for (a
    day greyed out in its calendar) is written down and not asked for again.

    dry_run only reports the plan. Returns the plan with what was done.
    """
    from src.calendars.calendar_xlim import prev_business_day
    from src.scrapers.lva import daily_path

    end_date = end_date or prev_business_day(date.today())
    if start_date is None:
        last = last_loaded_date()
        if last is None:
            raise ValueError(
                "No LVA data is loaded yet, so there is no date to continue from: "
                f"give a start date (the portal starts on {DEFAULT_START}).")
        start_date = last + timedelta(days=1)
    result = {"start": start_date, "end": end_date, "eligible": 0, "on_disk": 0, "missing": 0,
              "known_no_table": 0, "downloaded": [], "failed": [], "no_table": [], "loaded": [],
              "dry_run": dry_run}
    if start_date > end_date:
        logger.info(f"lva backfill: nothing to do, loaded through {start_date - timedelta(days=1)}.")
        return result

    plan = plan_range(start_date, end_date, lambda d: daily_path(d).exists(), known_no_table())
    result.update(start=plan["start"], eligible=len(plan["eligible"]),
                  on_disk=len(plan["on_disk"]), missing=len(plan["missing"]),
                  known_no_table=len(plan["no_table"]))
    sessions = chunks(plan["missing"], chunk_days) if download else []
    logger.info(
        f"=== prices/lva | backfill {plan['start']}..{end_date} | "
        f"{len(plan['eligible'])} weekdays: {len(plan['on_disk'])} on disk, "
        f"{len(plan['no_table'])} known to have no table, {len(plan['missing'])} missing"
        + (f" -> {len(sessions)} download session(s)" if download else " (not downloading)") + " ===")
    if dry_run:
        for i, days in enumerate(sessions, start=1):
            logger.info(f"  session {i}: {days[0]}..{days[-1]} ({len(days)} days)")
        return result

    # Each session's stretch runs from where the previous one ended, so the
    # days already on disk between sessions are loaded too, each once.
    cursor = plan["start"]
    if sessions:
        from src.configs.machine_config import assert_scraper
        from src.scrapers.lva import download_range

        assert_scraper()
        for i, days in enumerate(sessions, start=1):
            logger.info(f"--- session {i}/{len(sessions)}: {days[0]}..{days[-1]} ({len(days)} days) ---")
            # The plan's own days, not the weekdays between the first and the
            # last: a day known to have no table that falls between two
            # missing ones is not asked for again.
            got = download_range(days[0], days[-1], timeout_seconds=timeout_seconds,
                                 pause_seconds=pause_seconds, days=days)
            result["downloaded"] += got["succeeded"]
            result["failed"] += got["failed"]
            result["no_table"] += got.get("no_data", [])
            remember_no_table(got.get("no_data", []))
            result["loaded"] += run_range(cursor, days[-1])
            cursor = days[-1] + timedelta(days=1)
            if len(got["failed"]) >= BACKFILL_EMPTY_SESSION and not got["succeeded"]:
                raise RuntimeError(
                    f"{len(got['failed'])} days of {days[0]}..{days[-1]} failed and none came "
                    "down. Check LVA_USER / LVA_PASSWORD in .env and that the portal opens by "
                    "hand; what was already downloaded is loaded.")
    if cursor <= end_date:
        result["loaded"] += run_range(cursor, end_date)

    logger.info(
        f"=== prices/lva backfill complete: {len(result['downloaded'])} downloaded, "
        f"{len(result['no_table'])} without a table, {len(result['failed'])} failed, "
        f"{len(result['loaded'])} days loaded ===")
    if result["no_table"]:
        logger.info(f"Without a table at the portal (greyed out in its calendar): "
                    f"{[str(d) for d in sorted(result['no_table'])][:40]}")
    if result["failed"]:
        logger.warning(f"Failed, will be asked for again on the next run: "
                       f"{[str(d) for d in sorted(result['failed'])][:40]}")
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
