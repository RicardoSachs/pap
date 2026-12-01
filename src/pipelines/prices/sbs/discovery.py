# src/pipelines/prices/sbs/discovery.py
# ---------------------------------------------------------------
# Shared SBS universe DISCOVERY / registration logic.
# Called as Step 1 in each SBS pipeline run() before _classify().
#
# HISTORY: this module lived at registry.py until the 2026-09 scheduler
# refactor reused that filename for the pipeline-dispatch table
# (run_sbs_pipelines), clobbering it. Restored from git (fac028a) under
# this name; registry.py is now ONLY the dispatch table.
#
# Discovers new instruments from the raw file DataFrame,
# diffs against already-registered codigo_sbs values in the DB,
# and registers new instruments directly into:
#   dim_entity
#   dim_entity_identifiers  (codigo_sbs + isin + a Bloomberg
#                            parsekyable alias '/isin/<ISIN>', see below)
#   dim_security            (skeleton only)
#   series_registry         (one row per field, status=backfill-pending)
#
# Bypasses series.csv entirely - SBS universe is discovered
# from the regulator files, not manually curated.
#
# created_at in series_registry records when each instrument
# first appeared in the SBS files, providing the audit trail.
#
# Bloomberg bridge: Bloomberg's refdata service accepts '/isin/<ISIN>'
# as a security string, so every ISIN-bearing instrument also gets a
# parsekyable identifier in that form (source 'bloomberg'). That is
# what makes the dim enrichment pipeline pick SBS-discovered entities
# up: it keys on dim_security rows that have a Bloomberg parsekyable.
# The alias is written with is_primary=False, so it becomes the current
# parsekyable only when the entity has none (first value is primary by
# the upsert rules) and never demotes a real ticker. When enrichment
# answers, PARSEKYABLE_DES is upserted as the new primary and the
# '/isin/' form stays an alias. Pass 0 re-touches existing instruments
# every run, so entities discovered before this existed get the alias
# on the next SBS run - no migration needed.
# Instrument types Bloomberg does not cover (BCRP certificates, local
# funds; config/pipelines.yaml prices.sbs.discovery.no_bloomberg_coverage)
# are registered like any other but get NO alias, so enrichment never
# spends a request on them.
# ---------------------------------------------------------------

import logging
from datetime import date, datetime
from typing import Optional

import pandas as pd

from src.db.connection import get_connection
from src.shared.config_loader import load_pipelines
from src.db.queries import (
    get_or_create_entity_id,
    upsert_entity_identifier,
    resolve_entity_id_from_identifier
)

logger = logging.getLogger(__name__)


# ---- Field sets per file type ---------------------------------
# Maps file type name to the series fields that should be
# registered in series_registry for each instrument.

FILE_TYPE_FIELDS = {
    "vector_completo": ["PX_LAST"],
    "rf_local": [
        "PX_CLEAN_MNT", "PX_CLEAN_PCT",
        "PX_DIRTY_MNT", "PX_DIRTY_PCT",
        "ACCRUED_INT", "YTM", "SPREAD",
        "YTW", "DURATION",
        "CHG_CLEAN", "CHG_DIRTY", "CHG_YTM",
    ],
    "rf_exterior": [
        "PX_CLEAN_MNT", "PX_CLEAN_PCT",
        "PX_DIRTY_MNT", "PX_DIRTY_PCT",
        "ACCRUED_INT", "CHG_DIRTY",
    ],
    "tipo_cambio": ["PX_BID", "PX_ASK", "CHG_BID", "CHG_ASK"],
    "dividendos": ["DIV_ADJ_FACTOR"],
}


# ---- Public entry point ----------------------------------------

def discover_and_register(
    raw_df: pd.DataFrame,
    file_type: str,
    run_date: date,
    domain: str = "prices",
    source: str = "sbs",
    frequency: str = "daily",
) -> int:
    """
    Discovers new instruments in raw_df and registers them in the DB.
    Called as Step 1 in each SBS pipeline run() before _classify().

    Two-pass registration:
        Pass 1: normal ISIN instruments
        Pass 2: X-ISIN instruments (separate entities, Bloomberg linkage via prefix)

    raw_df:    raw DataFrame from read_raw() in extract.py.
               Must contain at minimum: codigo_sbs, isin (optional),
               tipo_instrumento (optional).
               For tipo_cambio: moneda_nocional, moneda_contraparte, fuente.

    file_type: one of vector_completo, rf_local, rf_exterior, tipo_cambio.
    run_date:  used as default_start_date for newly registered series.

    Returns number of new series registered.
    """
    if raw_df.empty:
        logger.info(f"registry [{file_type}]: empty DataFrame, nothing to register.")
        return 0

    fields = FILE_TYPE_FIELDS.get(file_type)
    if not fields:
        logger.warning(f"registry: unknown file_type '{file_type}'. Skipping.")
        return 0

    if file_type == "tipo_cambio":
        return _register_fx(
            raw_df=raw_df,
            fields=fields,
            run_date=run_date,
            domain=domain,
            source=source,
            frequency=frequency,
        )
    else:
        return _register_securities(
            raw_df=raw_df,
            file_type=file_type,
            fields=fields,
            run_date=run_date,
            domain=domain,
            source=source,
            frequency=frequency,
        )


# ---- Securities registration (vector_completo, rf_local, rf_exterior) --

def _register_securities(
    raw_df: pd.DataFrame,
    file_type: str,
    fields: list[str],
    run_date: date,
    domain: str,
    source: str,
    frequency: str,
) -> int:
    """
    Registers bond/equity securities from SBS files.
    One entity per codigo_sbs, multiple series per entity (one per field).

    Three passes:
        Pass 0: register missing series for EXISTING instruments
        Pass 1: normal ISIN instruments (new entities)
        Pass 2: X-ISIN instruments (separate entities)
    """
    # Get already-registered codigo_sbs values
    with get_connection() as conn:
        existing = _get_existing_sbs_codes(conn)

    # Unique instruments in file. `date` is carried through when present
    # (the set-based backfill registration frame has it - latest date each
    # code appeared) so identifier observations get per-code seen dates.
    # That is what keeps primary-code promotion chronological instead of
    # processing-order-dependent.
    cols = ["codigo_sbs", "isin", "tipo_instrumento", "emisor", "moneda"]
    cols += [c for c in ("date", "first_date") if c in raw_df.columns]
    instruments = (
        raw_df[cols]
        .drop_duplicates(subset=["codigo_sbs"])
        .dropna(subset=["codigo_sbs"])
    )

    # Span mode only (the backfill frame carries first_date + date per
    # code): the window each code was priced in, so the coexistence test
    # compares DATES instead of mere presence in a multi-year span.
    code_windows: dict[str, tuple[date, date]] = {}
    if "first_date" in instruments.columns and "date" in instruments.columns:
        for _, r in instruments.iterrows():
            first, last = _as_date(r["first_date"]), _as_date(r["date"])
            if first and last:
                code_windows[str(r["codigo_sbs"]).strip()] = (first, last)

    new_instruments = instruments[
        ~instruments["codigo_sbs"].astype(str).isin(existing)
    ]
    # Every code alive in this file (or span): the coexistence test in
    # _register_normal_instrument needs it to tell a re-code from a
    # second listing.
    file_codes = frozenset(instruments["codigo_sbs"].astype(str).str.strip())

    # ===================== PASS 0: existing instruments =====================
    # The entity and identifiers already exist (e.g. from vector_completo),
    # but this file_type's fields may not have series rows yet.
    # ON CONFLICT DO NOTHING makes this safe to re-run.
    existing_instruments = instruments[
        instruments["codigo_sbs"].astype(str).isin(existing)
    ]
    registered_existing = 0
    if not existing_instruments.empty:
        with get_connection() as conn:
            for _, row in existing_instruments.iterrows():
                codigo_sbs = str(row["codigo_sbs"]).strip()
                entity_id = resolve_entity_id_from_identifier(
                    conn, id_type="codigo_sbs", id_value=codigo_sbs, source="sbs"
                )
                if entity_id:
                    seen = _row_seen_date(row, run_date)
                    # Refresh the code's observation window so primary
                    # promotion tracks the latest-seen code, and record a
                    # changed ISIN as an alias (same code, new ISIN - e.g.
                    # restructurings; X-ISINs stay under id_type='isin_x').
                    upsert_entity_identifier(
                        conn, entity_id, "codigo_sbs", codigo_sbs, "sbs",
                        is_primary=True, seen_date=seen,
                    )
                    isin = _clean(row.get("isin"))
                    if isin and not _is_x_isin(isin):
                        upsert_entity_identifier(
                            conn, entity_id, "isin", isin, "internal",
                            is_primary=False, seen_date=seen,
                        )
                        _upsert_bloomberg_isin_alias(
                            conn, entity_id, isin, seen, row.get("tipo_instrumento")
                        )
                    registered_existing += _register_series(
                        conn, entity_id, fields, run_date, domain, source, frequency
                    )
        if registered_existing:
            logger.info(
                f"registry [{file_type}]: {registered_existing} new series "
                f"registered for existing instruments."
            )
    # ===================== END PASS 0 =====================

    if new_instruments.empty:
        logger.info(
            f"registry [{file_type}]: no new instruments found "
            f"({len(instruments)} already registered)."
        )
        return registered_existing

    logger.info(
        f"registry [{file_type}]: {len(new_instruments)} new instruments "
        f"found in file. Registering..."
    )

    # Split into normal and X-ISIN
    normal_rows = new_instruments[
        ~new_instruments["isin"].apply(_is_x_isin)
    ]
    x_isin_rows = new_instruments[
        new_instruments["isin"].apply(_is_x_isin)
    ]

    registered = 0

    # Pass 1: normal ISINs
    if not normal_rows.empty:
        logger.info(
            f"registry [{file_type}]: Pass 1 - "
            f"{len(normal_rows)} normal ISIN instruments."
        )
        with get_connection() as conn:
            for _, row in normal_rows.iterrows():
                registered += _register_normal_instrument(
                    conn, row, fields, run_date, domain, source, frequency,
                    file_codes, code_windows,
                )

    # Pass 2: X-ISINs (always separate entities, after Pass 1)
    if not x_isin_rows.empty:
        logger.info(
            f"registry [{file_type}]: Pass 2 - "
            f"{len(x_isin_rows)} X-ISIN instruments."
        )
        with get_connection() as conn:
            for _, row in x_isin_rows.iterrows():
                registered += _register_x_isin_instrument(
                    conn, row, fields, run_date, domain, source, frequency
                )

    total = registered + registered_existing
    logger.info(
        f"registry [{file_type}]: {total} new series registered "
        f"({registered} new instruments, {registered_existing} existing instruments)."
    )
    return total


def _register_normal_instrument(
    conn,
    row,
    fields: list[str],
    run_date: date,
    domain: str,
    source: str,
    frequency: str,
    file_codes: frozenset[str] = frozenset(),
    code_windows: dict[str, tuple[date, date]] | None = None,
) -> int:
    """
    Registers a normal ISIN instrument.
    Attempts to resolve against existing entity via ISIN.
    Creates new entity if not found.

    Coexistence test: an ISIN identifies an issue, not a listing, so a
    new code sharing an ISIN with an existing entity is EITHER a re-code
    (SBS renumbered the instrument) OR a second listing (same issue,
    other market/currency - e.g. CNQ in USD and in CAD). A re-code
    replaces the old code; a second listing trades alongside it. So if
    any code of the matched entity is alive in the same file
    (file_codes), the new code is a separate instrument and gets its
    own entity. Linking it would blend two price series into one.

    In span mode (the set-based backfill) "the same file" is years of
    files, where an old code and its successor both appear. There
    code_windows gives each code's (first, last) priced date and two
    codes coexist only if those windows overlap by more than
    RECODE_OVERLAP_DAYS; sequential codes are a re-code.
    """
    codigo_sbs       = str(row["codigo_sbs"]).strip()
    isin             = _clean(row.get("isin"))
    tipo_instrumento = _clean(row.get("tipo_instrumento"))
    seen             = _row_seen_date(row, run_date)

    # Try to resolve existing entity via ISIN
    entity_id = None
    if isin:
        entity_id = resolve_entity_id_from_identifier(
            conn, id_type="isin", id_value=isin, source=None
        )
        
        # logger.info(
        #     f'entity_id found from isin:{entity_id}'
        #     f'isin:{isin}') #

    if entity_id is not None and file_codes:
        coexisting = _entity_sbs_codes(conn, entity_id) & file_codes - {codigo_sbs}
        if code_windows:
            coexisting = {
                c for c in coexisting
                if _windows_overlap(code_windows.get(codigo_sbs), code_windows.get(c))
            }
        if coexisting:
            logger.info(
                f"SBS {codigo_sbs}: ISIN {isin} is owned by entity_id={entity_id} "
                f"whose code(s) {sorted(coexisting)} trade in the same file - "
                f"second listing, not a re-code. Creating a separate entity."
            )
            entity_id = None

    if entity_id is None:
        #logger.info('Creating entity')
        # New entity
        internal_code = f"SBS_{codigo_sbs}"
        entity_id = get_or_create_entity_id(
            conn,
            procode=internal_code,
            entity_type="security",
            name=_derive_name(row),
        )
        # dim_security skeleton
        conn.execute(
            """
            INSERT INTO dim_security (entity_id, security_type)
            VALUES (%s, %s)
            ON CONFLICT (entity_id) DO NOTHING
            """,
            (entity_id, tipo_instrumento),
        )
    else:
        logger.debug(
            f"Linked SBS instrument {codigo_sbs} to existing "
            f"entity_id={entity_id} via ISIN {isin}."
        )
    # Always store codigo_sbs on the entity (new or existing). Identifiers
    # are MULTI-VALUED: a re-coded instrument (resolved via ISIN above) gets
    # the new code as an ADDITIONAL row - the latest-seen code becomes
    # primary and the old one persists as an alias for historical joins.
    upsert_entity_identifier(
        conn, entity_id, "codigo_sbs", codigo_sbs, "sbs",
        is_primary=True, seen_date=seen,
    )
    # ISIN stored as source="internal" - universal standard identifier
    if isin:
        upsert_entity_identifier(
            conn, entity_id, "isin", isin, "internal",
            is_primary=False, seen_date=seen,
        )
        _upsert_bloomberg_isin_alias(conn, entity_id, isin, seen, tipo_instrumento)

    return _register_series(
        conn, entity_id, fields, run_date, domain, source, frequency
    )


def _register_x_isin_instrument(
    conn,
    row,
    fields: list[str],
    run_date: date,
    domain: str,
    source: str,
    frequency: str,
) -> int:
    """
    Registers an X-ISIN instrument as a SEPARATE entity.

    X-ISIN variants cannot share an entity with their parent because
    series_registry requires unique (entity_id, field, source) and
    both variants report the same fields from source='sbs'.

    Attempts parent ISIN prefix lookup for Bloomberg enrichment linkage.
    Stores parent_entity_id as a reference identifier if found.
    Flags unresolved cases with a warning.
    """
    codigo_sbs       = str(row["codigo_sbs"]).strip()
    isin_x           = _clean(row.get("isin"))
    tipo_instrumento = _clean(row.get("tipo_instrumento"))
    seen             = _row_seen_date(row, run_date)

    # Always create a new entity for this X-ISIN variant
    internal_code = f"SBS_{codigo_sbs}"
    entity_id = get_or_create_entity_id(
        conn,
        procode=internal_code,
        entity_type="security",
        name=_derive_name(row),
    )

    # dim_security skeleton
    conn.execute(
        """
        INSERT INTO dim_security (entity_id, security_type)
        VALUES (%s, %s)
        ON CONFLICT (entity_id) DO NOTHING
        """,
        (entity_id, tipo_instrumento),
    )

    # Store X-ISIN and codigo_sbs
    upsert_entity_identifier(
        conn, entity_id, "codigo_sbs", codigo_sbs, "sbs",
        is_primary=True, seen_date=seen,
    )
    if isin_x:
        upsert_entity_identifier(
            conn, entity_id, "isin_x", isin_x, "sbs",
            is_primary=False, seen_date=seen,
        )

    # Attempt parent resolution via ISIN prefix (first 11 chars)
    if isin_x:
        prefix        = isin_x[:-1]   # strip the X
        parent_entity = _resolve_by_isin_prefix(conn, prefix)

        if parent_entity:
            # Store parent entity reference for Bloomberg enrichment
            # This is NOT a merge - just a hint for enrichment pipelines
            upsert_entity_identifier(
                conn, entity_id,
                id_type="isin_prefix",
                id_value=prefix,
                source="sbs",
                is_primary=False,
            )
            upsert_entity_identifier(
                conn, entity_id,
                id_type="parent_entity_id",
                id_value=str(parent_entity),
                source="sbs",
                is_primary=True,    # latest resolution is the current hint
                seen_date=seen,
            )
            logger.debug(
                f"X-ISIN {isin_x} (entity_id={entity_id}) linked to "
                f"parent entity_id={parent_entity} via prefix {prefix}."
            )
        else:
            # Store prefix only - flag for manual review
            upsert_entity_identifier(
                conn, entity_id,
                id_type="isin_prefix",
                id_value=prefix,
                source="sbs",
                is_primary=False,
            )
            logger.warning(
                f"X-ISIN {isin_x} (codigo_sbs={codigo_sbs}): "
                f"no parent entity found for prefix '{prefix}'. "
                f"Bloomberg enrichment will not be linked until "
                f"parent instrument is onboarded. "
                f"entity_id={entity_id} flagged for manual review."
            )

    return _register_series(
        conn, entity_id, fields, run_date, domain, source, frequency
    )


# ---- FX registration (tipo_cambio) -----------------------------

def _register_fx(
    raw_df: pd.DataFrame,
    fields: list[str],
    run_date: date,
    domain: str,
    source: str,
    frequency: str,
) -> int:
    """
    Registers FX currency pairs from tipo_cambio file.
    Internal code: SBS_FX_{moneda_nocional}_{moneda_contraparte}_{fuente}
    One entity per pair+source, multiple series per entity.
    """
    with get_connection() as conn:
        existing = _get_existing_sbs_codes(conn)

    pairs = (
        raw_df[["moneda_nocional", "moneda_contraparte", "fuente"]]
        .drop_duplicates()
        .dropna(subset=["moneda_nocional", "moneda_contraparte", "fuente"])
    )

    registered = 0

    with get_connection() as conn:
        for _, row in pairs.iterrows():
            mn  = str(row["moneda_nocional"]).strip()
            mc  = str(row["moneda_contraparte"]).strip()
            src = str(row["fuente"]).strip()

            # Unique codigo for this pair+source
            codigo_sbs    = f"FX_{mn}_{mc}_{src}"
            internal_code = f"SBS_{codigo_sbs}"

            if codigo_sbs in existing:
                continue

            # 1. dim_entity
            entity_id = get_or_create_entity_id(
                conn,
                procode=internal_code,
                entity_type="security",
                name=f"{mn}/{mc} ({src})",
            )

            # 2. dim_entity_identifiers
            upsert_entity_identifier(
                conn, entity_id,
                id_type="codigo_sbs",
                id_value=codigo_sbs,
                source="sbs",
                is_primary=True,
                seen_date=run_date,
            )

            # Store pair components for pipeline lookup
            for id_type, id_value in [
                ("moneda_nocional",    mn),
                ("moneda_contraparte", mc),
                ("fuente",             src),
            ]:
                upsert_entity_identifier(
                    conn, entity_id, id_type, id_value, "sbs",
                    is_primary=False, seen_date=run_date,
                )

            # 3. dim_security skeleton
            conn.execute(
                """
                INSERT INTO dim_security (entity_id, security_type)
                VALUES (%s, 'fx')
                ON CONFLICT (entity_id) DO NOTHING
                """,
                (entity_id,),
            )

            # 4. dim_security_fx
            # cur = conn.execute(
            #     "SELECT security_id FROM dim_security WHERE entity_id = %s",
            #     (entity_id,),
            # )
            # sec = cur.fetchone()
            # if sec:
            #     conn.execute(
            #         """
            #         INSERT INTO dim_security_fx
            #             (security_id, base_currency, quote_currency, pair, fx_type)
            #         VALUES (%s, %s, %s, %s, 'spot')
            #         ON CONFLICT (security_id) DO NOTHING
            #         """,
            #         (sec["security_id"], mn, mc, f"{mn}/{mc}"),
            #     )

            # 5. series_registry - one row per field
            for field in fields:
                # Store pair metadata on series for lookup in transform
                cur = conn.execute(
                    """
                    INSERT INTO series_registry (
                        entity_id, field, domain, source, frequency,
                        default_start_date, status
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'backfill-pending')
                    ON CONFLICT (entity_id, field, source) DO NOTHING
                    """,
                    (
                        entity_id, field, domain, source, frequency,
                        run_date.isoformat(),
                    ),
                )
                if cur.rowcount > 0:
                    registered += 1

            logger.debug(f"Registered FX: {internal_code} | {len(fields)} series")

    logger.info(
        f"registry [tipo_cambio]: {registered} new series registered."
    )
    return registered


# ---- Helpers ---------------------------------------------------

def _register_series(
    conn,
    entity_id: int,
    fields: list[str],
    run_date: date,
    domain: str,
    source: str,
    frequency: str,
) -> int:
    """Inserts series_registry rows for each field. Returns count inserted."""
    inserted = 0
    for field in fields:
        cur = conn.execute(
            """
            INSERT INTO series_registry (
                entity_id, field, domain, source, frequency,
                default_start_date, status
            ) VALUES (%s, %s, %s, %s, %s, %s, 'backfill-pending')
            ON CONFLICT (entity_id, field, source) DO NOTHING
            """,
            (entity_id, field, domain, source, frequency, run_date.isoformat()),
        )
        if cur.rowcount > 0:
            inserted += 1
    return inserted


def _get_existing_sbs_codes(conn) -> set[str]:
    """Returns set of all codigo_sbs values already registered."""
    cur = conn.execute(
        """
        SELECT id_value FROM dim_entity_identifiers
        WHERE id_type = 'codigo_sbs' AND source = 'sbs'
        """
    )
    rows = cur.fetchall()
    return {r["id_value"] for r in rows}


def _resolve_by_isin_prefix(conn, prefix: str) -> Optional[int]:
    """
    Finds entity_id whose ISIN starts with the given 11-char prefix.
    Returns entity_id if exactly one match found, None otherwise.
    Multiple matches are logged as a warning.
    """
    cur = conn.execute(
        """
        SELECT DISTINCT entity_id FROM dim_entity_identifiers
        WHERE id_type = 'isin'
          AND source  = 'internal'
          AND LEFT(id_value, 11) = %s
        """,
        (prefix,),
    )
    rows = cur.fetchall()

    if len(rows) == 1:
        return rows[0]["entity_id"]
    if len(rows) > 1:
        logger.warning(
            f"ISIN prefix '{prefix}' matched {len(rows)} entities: "
            f"{[r['entity_id'] for r in rows]}. Cannot resolve uniquely."
        )
    return None


def _entity_sbs_codes(conn, entity_id: int) -> set[str]:
    """All codigo_sbs values (current and aliases) recorded for an entity."""
    cur = conn.execute(
        """
        SELECT id_value FROM dim_entity_identifiers
        WHERE entity_id = %s AND id_type = 'codigo_sbs' AND source = 'sbs'
        """,
        (entity_id,),
    )
    return {r["id_value"] for r in cur.fetchall()}


# Days two codes of one ISIN may both be priced and still count as a
# re-code (SBS publishing old and new side by side during a transition).
RECODE_OVERLAP_DAYS = 7


def _windows_overlap(a, b) -> bool:
    """
    True if two (first, last) priced-date windows overlap by more than
    RECODE_OVERLAP_DAYS. An unknown window counts as overlapping: without
    dates, presence in the same span is all there is to go on.
    """
    # ponytail: windows, not shared priced days - a code that goes quiet
    # for years and returns reads as overlapping whatever traded in the
    # gap. Count common staged dates if that ever misfires.
    if not a or not b:
        return True
    return (min(a[1], b[1]) - max(a[0], b[0])).days + 1 > RECODE_OVERLAP_DAYS


def _as_date(val) -> Optional[date]:
    """Plain date from a date / datetime / Timestamp cell; None if missing."""
    if isinstance(val, datetime):
        return val.date()
    return val if isinstance(val, date) else None


def _is_x_isin(val) -> bool:
    """
    True if val is an SBS synthetic ISIN: 12 chars whose last char is a
    letter. A real ISIN always ends in a numeric check digit; SBS swaps
    it for a letter to mint a variant of the parent issue (X for its
    X-ISINs, C seen on CAD listings of dual-listed equities, ...).
    """
    if val is None:
        return False
    s = str(val).strip().upper()
    return len(s) == 12 and s[-1].isalpha()


def bloomberg_isin_parsekyable(isin: str) -> str:
    """Bloomberg security string that resolves an ISIN: '/isin/PE1000000001'."""
    return f"/isin/{isin}"


def _no_bloomberg_coverage() -> frozenset[str]:
    """Normalised tipo_instrumento values Bloomberg does not cover (config)."""
    cfg = load_pipelines().get("pipelines", {}).get("prices", {}).get("sbs", {})
    values = cfg.get("discovery", {}).get("no_bloomberg_coverage") or []
    return frozenset(_norm_tipo(v) for v in values)


def _norm_tipo(val) -> str:
    """'FON. INV. TRAD' and 'fon.inv.trad' compare equal: upper, no whitespace."""
    return "".join(str(val).split()).upper()


def bloomberg_covered(tipo_instrumento) -> bool:
    """False for instrument types configured as not covered by Bloomberg.
    Unknown or missing type counts as covered (let Bloomberg decide)."""
    tipo = _clean(tipo_instrumento)
    return tipo is None or _norm_tipo(tipo) not in _no_bloomberg_coverage()


def _upsert_bloomberg_isin_alias(
    conn, entity_id: int, isin: str, seen: date, tipo_instrumento=None,
) -> None:
    """
    Records the '/isin/<ISIN>' form as a Bloomberg parsekyable ALIAS
    (is_primary=False): current only while the entity has no other
    parsekyable, never demoting a real ticker. See the module banner.
    Skipped for instrument types Bloomberg does not cover.
    """
    if not bloomberg_covered(tipo_instrumento):
        return
    upsert_entity_identifier(
        conn, entity_id, "parsekyable", bloomberg_isin_parsekyable(isin),
        "bloomberg", is_primary=False, seen_date=seen,
    )


def _derive_name(row) -> Optional[str]:
    """Derives a human-readable name from available row attributes."""
    emisor = _clean(row.get("emisor"))
    tipo   = _clean(row.get("tipo_instrumento"))
    isin   = _clean(row.get("isin"))
    parts  = [p for p in [emisor, tipo, isin] if p]
    return " | ".join(parts) if parts else None


def _clean(val) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    return s if s and s.lower() not in ("nan", "none", "") else None


def _row_seen_date(row, run_date: date) -> date:
    """
    Observation date for identifier rows: the row's own `date` when the
    frame carries one (the set-based backfill registration frame does -
    the latest date each code appeared), else run_date. Normalized to a
    plain date so primacy comparisons in upsert_entity_identifier are
    type-safe (pd.Timestamp is a datetime subclass).
    """
    try:
        d = row.get("date")
    except AttributeError:
        return run_date
    if isinstance(d, datetime):
        return d.date()
    return d if isinstance(d, date) else run_date
