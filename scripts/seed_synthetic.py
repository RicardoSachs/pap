# scripts/seed_synthetic.py
# ---------------------------------------------------------------
# Fills a LOCAL development database with synthetic data, so the API
# and the dashboards can be developed away from the office.
#
#   python scripts/seed_synthetic.py
#
# Reads .env.dev (PGETL_ENV_FILE, see src/shared/env.py) and REFUSES to
# run unless PG_HOST is local and PG_DBNAME ends in '_dev': the first
# thing it does is DROP SCHEMA public. Every run rebuilds from zero.
#
# What is invented here (the INPUTS a vendor would deliver):
#   dims          securities (equities, funds, bonds), identifiers, FX
#   fact_prices   bloomberg + sbs series, SBS FX bid/ask, SPP valor cuota
#   positions     securities, deposits, cash, forwards, net receivables
#                 and the valuation row, for the four house funds
#   operations    job_runs, scheduler_heartbeat
# What is NOT invented (the real pipelines run over those inputs):
#   benchmarks    definitions.define + materialize
#   contribution  contribution.run_full (+ its tie-out check)
#   tracking err  tracking_error.run_series
#
# Consistency the screens rely on:
#   - NAV (valor_cartera) IS the sum of the in_nav positions, so the
#     view's weights add to 1 and vw_positions_recon.gap_pen is ~0.
#   - No subscriptions or redemptions: the cuota return is the NAV
#     return, and the house SPP valor cuota is that same series.
#   - A trade is funded from the main PEN cash account and carries
#     monto_ordenes_renta, a dividend / coupon lands in that account
#     and carries its monto_*: per-holding P&L is price move only.
#   - Forward MTM sits inside the PEN net receivable (in_nav = FALSE
#     on the forward rows), as FMS does.
#
# Every name, ticker and code is invented ('SYN', ISIN country 'ZZ').
# The four AFPs come from config/afps.yaml; their figures are random.
#
# Random draws are seeded per series NAME and are prefix-stable, so a
# re-run on a later day extends the same history instead of redrawing it.
#
# Deviations from the house conventions, on purpose: logic lives in a
# script (nothing schedules or imports it) and inserts use executemany
# (a one-shot seed of ~500k rows, not a vendor load).
# ---------------------------------------------------------------

import logging
import os
import sys
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("PGETL_ENV_FILE", ".env.dev")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import yaml

from src.calendars.calendar_sbs import prev_reporting_day, reporting_days_in_range
from src.db.bootstrap import create_db, create_schema
from src.db.connection import get_connection
from src.pipelines.analytics.benchmark import definitions
from src.pipelines.analytics.benchmark.materialize import materialize
from src.pipelines.analytics.contribution import run as contribution
from src.pipelines.analytics.tracking_error import run as tracking_error
from src.pipelines.prices.sbs.valor_cuota import afps
from src.shared.config_pg import get_db_config
from src.shared.logging import setup_logging
from src.shared.paths import CONFIG_DIR

logger = logging.getLogger(__name__)

PRICES_START = date(2022, 1, 3)      # covers the 756-day TE window before POSITIONS_START
POSITIONS_START = date(2025, 7, 1)
SPP_START = date(2016, 1, 4)         # the tablero's 10Y window
SPP_BOOK_START = date(2024, 1, 2)    # cuotas / fondo only exist since the daily scrape
BENCH_START = date(2022, 6, 1)
FACE = 1000.0                        # bond face value per unit

# fund type -> AUM (PEN) and the share of it in each sleeve; the rest is net receivables
FUNDS = {
    0: dict(aum=2.0e9, eq=0.00, fd=0.00, bd=0.40, dep=0.45, cash=0.145, n=(0, 0, 10), n_dep=12, n_fw=1),
    1: dict(aum=6.0e9, eq=0.12, fd=0.08, bd=0.60, dep=0.12, cash=0.075, n=(12, 5, 18), n_dep=10, n_fw=3),
    2: dict(aum=25.0e9, eq=0.30, fd=0.20, bd=0.38, dep=0.06, cash=0.055, n=(26, 9, 20), n_dep=8, n_fw=6),
    3: dict(aum=5.0e9, eq=0.50, fd=0.28, bd=0.15, dep=0.03, cash=0.035, n=(30, 10, 10), n_dep=4, n_fw=5),
}
# benchmark constituents per fund type: index procode -> weight
BENCHMARKS = {
    0: {"SYN_IDX_PEN_MM": 100},
    1: {"SYN_IDX_GLOBAL_EQ": 10, "SYN_IDX_LOCAL_EQ": 10, "SYN_IDX_LOCAL_BOND": 50, "SYN_IDX_GLOBAL_BOND": 30},
    2: {"SYN_IDX_GLOBAL_EQ": 30, "SYN_IDX_LOCAL_EQ": 15, "SYN_IDX_LOCAL_BOND": 35, "SYN_IDX_GLOBAL_BOND": 20},
    3: {"SYN_IDX_GLOBAL_EQ": 50, "SYN_IDX_LOCAL_EQ": 25, "SYN_IDX_LOCAL_BOND": 15, "SYN_IDX_GLOBAL_BOND": 10},
}
# factor -> (annual drift, annual vol); order fixes the correlation matrix below
FACTORS = {"geq": (0.08, 0.16), "leq": (0.07, 0.18), "gbd": (0.03, 0.05), "lbd": (0.055, 0.04)}
FACTOR_CORR = np.array([[1.0, 0.5, 0.1, 0.1],
                        [0.5, 1.0, 0.1, 0.2],
                        [0.1, 0.1, 1.0, 0.4],
                        [0.1, 0.2, 0.4, 1.0]])
INDEX_FACTOR = {"SYN_IDX_GLOBAL_EQ": ("geq", "USD"), "SYN_IDX_LOCAL_EQ": ("leq", "PEN"),
                "SYN_IDX_GLOBAL_BOND": ("gbd", "USD"), "SYN_IDX_LOCAL_BOND": ("lbd", "PEN")}
# SPP fund type -> (annual drift, annual vol) before the positions window
SPP_PROFILE = {0: (0.045, 0.005), 1: (0.055, 0.03), 2: (0.07, 0.06), 3: (0.08, 0.11)}

LOCAL_PLACES = ["Altiplano", "Cordillera", "Pacifico", "Amazonas", "Titicaca", "Huascaran",
                "Misti", "Paracas", "Colca", "Ucayali", "Sechura", "Vilcanota"]
LOCAL_KINDS = [("Minera", "Materials"), ("Banco", "Financials"), ("Cementos", "Materials"),
               ("Energia", "Utilities"), ("Alimentos", "Consumer Staples"),
               ("Telecom", "Communication Services")]
FOREIGN_NAMES = ["Zentrix", "Quorvane", "Brivaro", "Talmera", "Oxbend", "Nuvalle", "Kordane",
                 "Fennick", "Halvern", "Calvessa", "Dunmoor", "Elvanto", "Glenvar", "Jorvik",
                 "Lathrop", "Mirevo", "Norvale", "Pellham", "Rivane", "Solmere", "Tavrin", "Wexmere"]
FOREIGN_KINDS = [("Technologies", "Information Technology"), ("Health", "Health Care"),
                 ("Financial", "Financials"), ("Energy", "Energy"),
                 ("Industries", "Industrials"), ("Retail", "Consumer Discretionary")]
EURO_NAMES = ["Aldebrecht", "Bergheim", "Castellan", "Dornfeld"]
FUND_NAMES = [("SYN Global Equity ETF", "geq", "Equity", "Global"),
              ("SYN US Large Cap ETF", "geq", "Equity", "United States"),
              ("SYN Europe Equity ETF", "geq", "Equity", "Europe"),
              ("SYN EM Equity ETF", "geq", "Equity", "Emerging Markets"),
              ("SYN Asia ex-Japan ETF", "geq", "Equity", "Asia"),
              ("SYN Global Tech ETF", "geq", "Equity", "Global"),
              ("SYN LatAm Equity Fund", "leq", "Equity", "Latin America"),
              ("SYN Global Infrastructure Fund", "geq", "Alternatives", "Global"),
              ("SYN US Aggregate Bond ETF", "gbd", "Fixed Income", "United States"),
              ("SYN Global HY Bond ETF", "gbd", "Fixed Income", "Global"),
              ("SYN EM Debt ETF", "gbd", "Fixed Income", "Emerging Markets"),
              ("SYN US Treasury 7-10 ETF", "gbd", "Fixed Income", "United States")]


# ---- random draws ------------------------------------------------------

def _rng(name: str) -> np.random.Generator:
    return np.random.default_rng(zlib.crc32(name.encode()))


def _shocks(name: str, n: int, k: int = 1) -> np.ndarray:
    """(n, k) standard normals; the first rows do not change when n grows."""
    return _rng(name).standard_normal((n, k))


def _walk(name: str, n: int, drift: float, vol: float, start: float) -> np.ndarray:
    r = drift / 252 + vol / np.sqrt(252) * _shocks(name, n)[:, 0]
    r[0] = 0.0
    return start * np.exp(np.cumsum(r))


# ---- guard and reset ---------------------------------------------------

def _reset() -> None:
    cfg = get_db_config()
    if cfg["host"] not in ("localhost", "127.0.0.1", "::1") or not cfg["dbname"].endswith("_dev"):
        raise SystemExit(
            f"Refusing to seed {cfg['dbname']} on {cfg['host']}: synthetic data only goes "
            f"to a local database whose name ends in '_dev' (check .env.dev).")
    with get_connection() as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    create_db()
    with get_connection() as conn:
        create_schema(conn)
    logger.info(f"{cfg['dbname']} on {cfg['host']}: schema rebuilt")


# ---- market: factors, FX, the security universe -------------------------

def _market(days: list[date]) -> dict:
    n = len(days)
    chol = np.linalg.cholesky(FACTOR_CORR)
    # seed name picked so the four indices end moderately up, not on a drawdown
    z = _shocks("factors142", n, len(FACTORS)) @ chol.T
    factors = {}
    for j, (key, (drift, vol)) in enumerate(FACTORS.items()):
        factors[key] = drift / 252 + vol / np.sqrt(252) * z[:, j]
    usd = _walk("fx_usd", n, 0.0, 0.06, 3.75)
    eur = usd * _walk("fx_eurusd", n, 0.0, 0.07, 1.08)
    return {"factors": factors, "fx": {"PEN": np.ones(n), "USD": usd, "EUR": eur}}


def _coupon_dates(maturity: date, first: date, last: date) -> list[date]:
    out, d = [], maturity
    while d > first - timedelta(days=200):
        if d <= last:
            out.append(d)
        month, year = (d.month - 6, d.year) if d.month > 6 else (d.month + 6, d.year - 1)
        d = date(year, month, min(d.day, 28))
    return sorted(out)


def _universe(days: list[date], market: dict) -> list[dict]:
    """
    One dict per security: identity, dim attributes, the series it has
    and its local-currency price path. 'price' is per unit held (a bond
    unit is FACE of nominal at the dirty price); 'cash' is what one unit
    pays on each day (dividend or coupon), local currency.
    """
    n, ord_days = len(days), np.array([d.toordinal() for d in days])
    f = market["factors"]
    secs: list[dict] = []

    def equity(name, ticker, ccy, country, exch, suffix, sector, factor, listed=None,
               bloomberg="active"):
        i = len(secs)
        beta = 0.7 + 0.6 * _rng(f"beta{ticker}").random()
        r = beta * f[factor] + 0.20 / np.sqrt(252) * _shocks(f"eq{ticker}", n)[:, 0]
        price = (8 + 140 * _rng(f"p0{ticker}").random()) * np.exp(np.cumsum(r))
        cash, factors_rows = np.zeros(n), []
        if i % 2 == 0 and bloomberg:                     # every other name pays a dividend
            yld = 0.015 + 0.03 * _rng(f"div{ticker}").random()
            month = 3 + i % 8
            for t in range(1, n):
                if days[t].month == month and days[t - 1].month != month:
                    cash[t] = price[t - 1] * yld
                    price[t:] *= 1 - yld
                    factors_rows.append((days[t], 1 - yld))
        secs.append(dict(
            cls="eq", ind_clase=146, name=name, ticker=ticker, ccy=ccy, country=country,
            exchange=exch, market_sector="Equity", security_type="Common Stock",
            procode=ticker, parsekyable=f"{ticker} {suffix} Equity", sector=sector,
            price=price, cash=cash, adj=factors_rows, listed=listed, bloomberg=bloomberg,
            sbs_fields={"PX_LAST": price}))

    for i, place in enumerate(LOCAL_PLACES):
        kind, sector = LOCAL_KINDS[i % len(LOCAL_KINDS)]
        equity(f"{kind} {place} SAA", f"{place[:5].upper()}C1", "PEN", "PE", "XLIM", "PE",
               sector, "leq",
               bloomberg=None if i == 10 else "inactive" if i == 11 else "active")
    for i, name in enumerate(FOREIGN_NAMES):
        kind, sector = FOREIGN_KINDS[i % len(FOREIGN_KINDS)]
        # short histories: the TE tiers 'short' (60-251 obs) and 'proxy' (< 60)
        listed = {20: date(2026, 6, 15), 21: date(2026, 10, 19)}.get(i)
        equity(f"{name} {kind} Inc", name[:4].upper(), "USD", "US", "XNYS", "US", sector,
               "geq", listed=listed)
    for i, name in enumerate(EURO_NAMES):
        kind, sector = FOREIGN_KINDS[(i + 2) % len(FOREIGN_KINDS)]
        equity(f"{name} {kind} AG", name[:3].upper(), "EUR", "DE", "XETR", "GY", sector, "geq")

    for i, (name, factor, asset_class, geography) in enumerate(FUND_NAMES):
        ticker = f"SY{''.join(w[0] for w in name.split()[1:])}"[:6].upper() + str(i)
        r = (0.85 + 0.03 * i) * f[factor] + 0.05 / np.sqrt(252) * _shocks(f"fd{i}", n)[:, 0]
        price = (25 + 15 * i) * np.exp(np.cumsum(r))
        secs.append(dict(
            cls="fd", ind_clase=146, name=name, ticker=ticker, ccy="USD", country="US",
            exchange="ARCX", market_sector="Equity",
            security_type="ETP" if "ETF" in name else "Open-End Fund",
            procode=ticker, parsekyable=f"{ticker} US Equity", fund_type=name.split()[-1],
            asset_class=asset_class, geography=geography,
            price=price, cash=np.zeros(n), adj=[], listed=None, bloomberg="active",
            sbs_fields={"PX_LAST": price}))

    issuers = ([("SYN SOB", "Govt", "BBB", "PEN", "lbd")] * 8
               + [(f"{LOCAL_KINDS[i % 6][0]} {LOCAL_PLACES[i]}", "Corp", "AA-", "PEN", "lbd") for i in range(6)]
               + [("SYN GLOBAL", "Govt", "BBB", "USD", "gbd")] * 4
               + [(FOREIGN_NAMES[i], "Corp", "A-", "USD", "gbd") for i in range(6)])
    for i, (issuer, msector, rating, ccy, factor) in enumerate(issuers):
        rng = _rng(f"bd{i}")
        coupon = round(3.5 + 4.0 * rng.random(), 2)
        maturity = date(2028 + int(rng.integers(0, 14)), 1 + int(rng.integers(0, 12)), 12)
        duration = min(maturity.year - 2026, 10) / 5 + 0.3
        r = duration * (f[factor] - FACTORS[factor][0] / 252) \
            + 0.01 / np.sqrt(252) * _shocks(f"bdr{i}", n)[:, 0]
        clean = (96 + 8 * rng.random()) * np.exp(np.cumsum(r))
        coupons = np.array([d.toordinal() for d in _coupon_dates(maturity, days[0], days[-1])])
        last = coupons[np.searchsorted(coupons, ord_days, side="right") - 1]
        accrued = coupon / 2 * np.minimum((ord_days - last) / 182.5, 1.0)
        dirty = clean + accrued
        cash = np.zeros(n)
        cash[1:] = np.where(last[1:] != last[:-1], coupon / 2 / 100 * FACE, 0.0)
        code = f"SYNB{i:04d}"
        sbs_fields = {"PX_LAST": dirty}
        if i != 13:                                      # one bond without a clean price
            sbs_fields["PX_CLEAN_PCT"] = clean
        secs.append(dict(
            cls="bd", ind_clase=145, name=f"{issuer} {coupon:.2f} {maturity:%d/%m/%y}",
            ticker=None, ccy=ccy, country="PE" if ccy == "PEN" else "US", exchange=None,
            market_sector=msector, security_type="Bond", procode=f"SBS_{code}",
            parsekyable=None, coupon=coupon, maturity=maturity, rating=rating,
            issue_date=date(maturity.year - 10, maturity.month, maturity.day),
            price=dirty / 100 * FACE, cash=cash, adj=[], listed=None, bloomberg=None,
            sbs_fields=sbs_fields))

    for i, s in enumerate(secs):
        s["codigo_sbs"] = s["procode"][4:] if s["cls"] == "bd" else f"SYN{s['cls'][0].upper()}{i:04d}"
        s["isin"] = f"ZZ{zlib.crc32(s['procode'].encode()) % 10**10:010d}"
        s["first"] = 0 if not s["listed"] else int(np.searchsorted(ord_days, s["listed"].toordinal()))
    return secs


# ---- dims, series and prices ---------------------------------------------

def _series(cur, entity_id: int, field: str, source: str, status: str = "active",
            domain: str = "prices") -> int:
    cur.execute(
        """INSERT INTO series_registry (entity_id, field, domain, source, frequency,
                                        default_start_date, status, last_run_status)
           VALUES (%s, %s, %s, %s, 'daily', %s, %s, 'success') RETURNING series_id""",
        (entity_id, field, domain, source, PRICES_START, status))
    return cur.fetchone()["series_id"]


def _entity(cur, procode: str, entity_type: str, name: str) -> int:
    cur.execute("INSERT INTO dim_entity (procode, entity_type, name) VALUES (%s, %s, %s) "
                "RETURNING entity_id", (procode, entity_type, name))
    return cur.fetchone()["entity_id"]


def _identifier(cur, entity_id: int, id_type: str, value: str, source: str) -> None:
    cur.execute(
        "INSERT INTO dim_entity_identifiers (entity_id, id_type, id_value, source, is_primary, "
        "first_seen_date) VALUES (%s, %s, %s, %s, TRUE, %s)",
        (entity_id, id_type, value, source, PRICES_START))


def _price_rows(series_id: int, source: str, days: list[date], values: np.ndarray,
                first: int = 0) -> list[tuple]:
    return [(series_id, d, v, source) for d, v in zip(days[first:], values[first:].tolist())]


INSERT_PRICE = "INSERT INTO fact_prices (series_id, date, price, source) VALUES (%s, %s, %s, %s)"


def _load_market(conn, days: list[date], market: dict, secs: list[dict]) -> dict:
    """Writes dims, series and prices; returns {index procode: series_id} plus 'USDPEN'."""
    cur = conn.cursor()
    rows: list[tuple] = []
    n = len(days)

    for s in secs:
        eid = s["entity_id"] = _entity(cur, s["procode"], "security", s["name"])
        cur.execute(
            """INSERT INTO dim_security (entity_id, ticker, name, short_name, security_name,
                                         currency, country, exchange, market_sector, security_type)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING security_id""",
            (eid, s["ticker"], s["name"], s["name"][:24], s["name"], s["ccy"], s["country"],
             s["exchange"], s["market_sector"], s["security_type"]))
        sid = cur.fetchone()["security_id"]
        if s["cls"] == "eq":
            cur.execute("INSERT INTO dim_security_equity (security_id, sector) VALUES (%s, %s)",
                        (sid, s["sector"]))
        elif s["cls"] == "fd":
            cur.execute("INSERT INTO dim_security_fund (security_id, fund_type, asset_class, "
                        "geography) VALUES (%s, %s, %s, %s)",
                        (sid, s["fund_type"], s["asset_class"], s["geography"]))
        else:
            cur.execute("INSERT INTO dim_security_bond (security_id, face_value, issue_date, "
                        "maturity_date, coupon_rate, rating) VALUES (%s, %s, %s, %s, %s, %s)",
                        (sid, FACE, s["issue_date"], s["maturity"], s["coupon"], s["rating"]))
        _identifier(cur, eid, "codigo_sbs", s["codigo_sbs"], "sbs")
        _identifier(cur, eid, "isin", s["isin"], "bloomberg" if s["bloomberg"] else "sbs")
        if s["bloomberg"]:
            _identifier(cur, eid, "parsekyable", s["parsekyable"], "bloomberg")
            series_id = _series(cur, eid, "PX_LAST", "bloomberg", status=s["bloomberg"])
            last = n if s["bloomberg"] == "active" else n - 120      # inactive: stopped quoting
            rows += _price_rows(series_id, "bloomberg", days[:last], s["price"][:last], s["first"])
        for field, values in s["sbs_fields"].items():
            noise = 1 + 0.0005 * _shocks(f"sbs{s['procode']}{field}", n)[:, 0]
            rows += _price_rows(_series(cur, eid, field, "sbs"), "sbs", days,
                                values * (noise if field == "PX_LAST" and s["cls"] != "bd" else 1),
                                s["first"])
        for day, factor in s["adj"]:
            cur.execute("INSERT INTO fact_adjustment_factors (entity_id, date, action_type, "
                        "factor, source) VALUES (%s, %s, 'dividend', %s, 'bloomberg')",
                        (eid, day, factor))

    # SBS FX (what the tracking error reads) and a Bloomberg FX series (benchmark FX legs)
    refs = {}
    for code in ("USD", "EUR"):
        mid = market["fx"][code]
        eid = _entity(cur, f"SBS_FX_{code}_PEN_DATATEC", "security", f"{code}/PEN (DATATEC)")
        _identifier(cur, eid, "codigo_sbs", f"FX_{code}_PEN_DATATEC", "sbs")
        rows += _price_rows(_series(cur, eid, "PX_BID", "sbs"), "sbs", days, mid * 0.9995)
        rows += _price_rows(_series(cur, eid, "PX_ASK", "sbs"), "sbs", days, mid * 1.0005)
    eid = _entity(cur, "USDPEN", "security", "USD/PEN spot")
    _identifier(cur, eid, "parsekyable", "USDPEN Curncy", "bloomberg")
    refs["USDPEN"] = _series(cur, eid, "PX_LAST", "bloomberg")
    rows += _price_rows(refs["USDPEN"], "bloomberg", days, market["fx"]["USD"])

    # the indices the benchmarks are built from
    for procode, (factor, _) in INDEX_FACTOR.items():
        eid = _entity(cur, procode, "index", procode.replace("SYN_IDX_", "SYN ").replace("_", " ").title())
        _identifier(cur, eid, "parsekyable", f"{procode[8:].replace('_', '')} Index", "bloomberg")
        refs[procode] = _series(cur, eid, "PX_LAST", "bloomberg")
        level = 1000 * np.exp(np.cumsum(market["factors"][factor]))
        rows += _price_rows(refs[procode], "bloomberg", days, level)
    eid = _entity(cur, "SYN_IDX_PEN_MM", "index", "Syn PEN Money Market")
    refs["SYN_IDX_PEN_MM"] = _series(cur, eid, "PX_LAST", "bloomberg")
    rows += _price_rows(refs["SYN_IDX_PEN_MM"], "bloomberg", days,
                        100 * np.exp(0.045 / 252 * np.arange(n)))

    cur.executemany(INSERT_PRICE, rows)
    logger.info(f"market: {len(secs)} securities, {len(rows)} price rows")
    return refs


# ---- positions -----------------------------------------------------------

def _simulate(fund: int, cfg: dict, days: list[date], t0: int, market: dict,
              secs: list[dict]) -> dict:
    """One fund over days[t0:]: per-table row tuples (without portfolio_id) and its NAV."""
    rng = _rng(f"fund{fund}")
    win = days[t0:]
    m = len(win)
    fx = {c: v[t0:] for c, v in market["fx"].items()}
    usd_all = market["fx"]["USD"]
    ordinals = np.array([d.toordinal() for d in days])
    aum = cfg["aum"]

    # securities --------------------------------------------------------
    held, weights = [], []
    for cls, count, budget in zip(("eq", "fd", "bd"), cfg["n"], (cfg["eq"], cfg["fd"], cfg["bd"])):
        pool = [i for i, s in enumerate(secs) if s["cls"] == cls and not s["listed"]]
        if count:
            # funds 2 and 3 always hold the awkward names (short history, no
            # or inactive Bloomberg series) so the TE tiers have something to show
            odd = [i for i, s in enumerate(secs) if s["cls"] == cls == "eq" and fund >= 2
                   and (s["listed"] or s["bloomberg"] != "active")]
            rest = [i for i in pool if i not in odd]
            pick = odd + list(rng.choice(rest, size=min(count, len(pool)) - len(odd), replace=False))
            held += [int(i) for i in pick]
            weights += list(rng.dirichlet(np.full(len(pick), 2.0)) * budget)
    fxm = np.column_stack([fx[secs[i]["ccy"]] for i in held])
    price = np.column_stack([secs[i]["price"][t0:] for i in held]) * fxm
    pay = np.column_stack([secs[i]["cash"][t0:] for i in held]) * fxm
    units = np.tile(np.array(weights) * aum / price[0], (m, 1))
    late = 0.0                                           # bought on listing day, from cash
    for col, i in enumerate(held):
        if secs[i]["first"] > t0:
            units[:secs[i]["first"] - t0, col] = 0.0
            late += weights[col] * aum
    for k in range(1, m):                                # a few trades each month start
        if win[k].month != win[k - 1].month:
            for col in rng.choice(len(held), size=min(3, len(held)), replace=False):
                units[k:, col] *= rng.uniform(0.85, 1.2)
    value = units * price
    orders, income = np.zeros_like(value), np.zeros_like(value)
    orders[1:] = -(units[1:] - units[:-1]) * price[1:]
    income[1:] = units[:-1] * pay[1:]

    sec_rows = []
    for k in range(m):
        for j, i in enumerate(held):
            s, prev = secs[i], k > 0
            if units[k, j] == 0 and (not prev or units[k - 1, j] == 0):
                continue                                 # not listed yet
            paid = float(income[k, j])
            sec_rows.append((
                s["entity_id"], win[k], "fms", s["ccy"], s["ind_clase"],
                float(value[k, j]), float(units[k, j]), float(price[k, j]),
                float(units[k - 1, j]) if prev else None,
                float(price[k - 1, j]) if prev else None,
                float(value[k - 1, j]) if prev else None,
                paid if s["cls"] == "bd" else 0.0, float(orders[k, j]), 0.0,
                paid if s["cls"] != "bd" else 0.0, 0.0))

    # deposits: fixed term, accrue, roll into a new order at maturity ------
    dep_rows, dep_total = [], np.zeros(m)
    for j in range(cfg["n_dep"]):
        ccy = "USD" if j % 5 == 4 else "PEN"
        term = (180, 360, 270)[j % 3]
        maturity = win[0] + timedelta(days=(j + 1) * term // cfg["n_dep"])
        start = maturity - timedelta(days=term)
        principal = cfg["dep"] * aum / cfg["n_dep"] / fx[ccy][0]
        rate = 0.045 + 0.02 * rng.random()
        order = 100000 * (fund + 1) + 1000 * j
        for k, day in enumerate(win):
            if day >= maturity:
                principal *= (1 + rate) ** (term / 360)
                start, maturity = maturity, maturity + timedelta(days=term)
                rate, order = 0.045 + 0.02 * rng.random(), order + 1
            pen = principal * (1 + rate) ** ((day - start).days / 360) * fx[ccy][k]
            dep_total[k] += pen
            dep_rows.append((order, day, "fms", f"60SYN{ccy}", ccy, float(pen), rate, term, maturity))

    # forwards: rolling 90-day USD hedges; MTM goes into the PEN net receivable
    fw_rows, mtm_total = [], np.zeros(m)
    usd_share = cfg["eq"] * 0.6 + cfg["fd"] + cfg["bd"] * 0.4
    notional = round(0.3 * usd_share * aum / fx["USD"][0] / cfg["n_fw"], -3)
    for j in range(cfg["n_fw"]):
        sells_usd = not (fund == 3 and j == cfg["n_fw"] - 1)      # one long-USD contract
        maturity = win[0] + timedelta(days=(j + 1) * 90 // cfg["n_fw"])
        roll = 0

        def strike(mat: date) -> float:
            at = np.searchsorted(ordinals, (mat - timedelta(days=90)).toordinal(), side="right") - 1
            return float(usd_all[max(at, 0)]) * 1.0025

        forward = strike(maturity)
        for k, day in enumerate(win):
            if day >= maturity:
                maturity, roll = maturity + timedelta(days=90), roll + 1
                forward = strike(maturity)
            spot = float(fx["USD"][k])
            mtm = notional * (forward - spot) * (1 if sells_usd else -1)
            mtm_total[k] += mtm
            fw_rows.append((
                f"FWSYN{fund}{j:02d}{roll:03d}", day, "fms", "USD", notional, spot,
                notional * spot, "PEN" if sells_usd else "USD", "USD" if sells_usd else "PEN",
                maturity, forward, forward, mtm))

    # cash: the first PEN account absorbs trades, dividends and coupons ----
    main = cfg["cash"] * aum * 0.5 + late + np.cumsum(orders.sum(axis=1) + income.sum(axis=1))
    accounts = [("B01", "Banco Sintetico Uno", "PEN", main),
                ("B02", "Banco Sintetico Dos", "PEN", np.full(m, cfg["cash"] * aum * 0.15)),
                ("B02", "Banco Sintetico Dos", "USD", np.full(m, cfg["cash"] * aum * 0.20 / fx["USD"][0])),
                ("B03", "Banco Sintetico Tres", "USD", np.full(m, cfg["cash"] * aum * 0.15 / fx["USD"][0]))]
    cash_rows, cash_total = [], np.zeros(m)
    for code, name, ccy, balance in accounts:
        pen = balance * fx[ccy]
        cash_total += pen
        for k, day in enumerate(win):
            cash_rows.append((code, ccy, f"CTA-{ccy}-{code}", day, "fms", name,
                              float(balance[k]), float(pen[k]), 0.005,
                              float(balance[k]) * 0.005 * (k % 30) / 360))

    # net receivables: constant operating balances + the forwards' MTM -----
    rest = 1 - cfg["eq"] - cfg["fd"] - cfg["bd"] - cfg["dep"] - cfg["cash"]
    usd_net = 0.3 * rest * aum / fx["USD"][0]
    nr_rows, nr_total = [], np.zeros(m)
    for k, day in enumerate(win):
        mtm, spot = float(mtm_total[k]), float(fx["USD"][k])
        cobrar_pen = 1.2 * rest * aum + max(mtm, 0.0)
        pagar_pen = 0.5 * rest * aum + max(-mtm, 0.0)
        nr_rows.append(("PEN", day, "fms", cobrar_pen, pagar_pen, cobrar_pen, pagar_pen, 1.0))
        nr_rows.append(("USD", day, "fms", 1.5 * usd_net, 0.5 * usd_net,
                        1.5 * usd_net * spot, 0.5 * usd_net * spot, spot))
        nr_total[k] = cobrar_pen - pagar_pen + usd_net * spot

    nav = value.sum(axis=1) + dep_total + cash_total + nr_total
    return {"nav": nav, "securities": sec_rows, "deposits": dep_rows, "forwards": fw_rows,
            "cash": cash_rows, "net_receivables": nr_rows}


POSITION_SQL = {
    "securities": """INSERT INTO fact_positions_securities (portfolio_id, security_entity_id, date,
        source, codigo_iso_moneda, ind_clase, importe_pen, cantidad, precio_pen, cantidad_anterior,
        precio_anterior_pen, importe_anterior_pen, monto_intereses_vencimiento_cupon,
        monto_ordenes_renta, monto_acciones_liberadas, monto_dividendos, monto_rescates)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
    "deposits": """INSERT INTO fact_positions_deposits (portfolio_id, id_orden_inversion, date,
        source, codigo_sbs, codigo_iso_moneda, importe_pen, tasa, dias_vigencia, fecha_vencimiento)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
    "forwards": """INSERT INTO fact_positions_forwards (portfolio_id, codigo_sbs, date, source,
        codigo_iso_moneda_nocional, valor_nocional, tipo_cambio_spot, nocional_soles, moneda_compra,
        moneda_venta, fecha_vencimiento, precio_forward, valor_strike, mtm_soles)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
    "cash": """INSERT INTO fact_positions_cash (portfolio_id, codigo_institucion, codigo_iso_moneda,
        codigo_instrumento, date, source, nombre_institucion, saldo_contable, monto_total_soles,
        tasa_interes, interes_acumulado) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
    "net_receivables": """INSERT INTO fact_positions_net_receivables (portfolio_id,
        codigo_iso_moneda, date, source, monto_cobrar, monto_pagar, monto_cobrar_soles,
        monto_pagar_soles, tipo_cambio) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
}


def _load_positions(conn, days: list[date], t0: int, market: dict, secs: list[dict]) -> dict:
    """Writes the four house funds; returns {fund type: (portfolio_id, NAV array)}."""
    cur = conn.cursor()
    out = {}
    for fund, cfg in FUNDS.items():
        cur.execute(
            "INSERT INTO dim_portfolio (procode, source, portfolio_type, display_name, "
            "base_currency, status) VALUES (%s, 'fms', 'own_account', %s, 'PEN', 'active') "
            "RETURNING portfolio_id", (f"FONDO{fund}", f"Fondo {fund}"))
        pid = cur.fetchone()["portfolio_id"]
        sim = _simulate(fund, cfg, days, t0, market, secs)
        for table, sql in POSITION_SQL.items():
            cur.executemany(sql, [(pid,) + row for row in sim[table]])
        out[fund] = (pid, sim["nav"])
        logger.info(f"FONDO{fund}: {len(sim['securities'])} security rows, "
                    f"NAV {sim['nav'][0]:,.0f} -> {sim['nav'][-1]:,.0f}")
    return out


# ---- SPP valor cuota and the funds' valuation -----------------------------

def _load_spp(conn, days: list[date], t0: int, funds: dict, spp_last: date) -> None:
    """
    The SPP book of every AFP, and fact_portfolio_valuation of the house
    funds. Inside the positions window the house valor cuota follows its
    NAV; peers follow the house with a small tracking noise.
    """
    cur = conn.cursor()
    afps.register_series(conn)
    grid = reporting_days_in_range(SPP_START, spp_last)
    n = len(grid)
    at = {d: i for i, d in enumerate(grid)}
    w0 = at[days[t0]]
    book0 = at[reporting_days_in_range(SPP_BOOK_START, spp_last)[0]]
    house = afps.key_of(afps.house_afp())
    rows = []

    for fund, (pid, nav) in funds.items():
        drift, vol = SPP_PROFILE[fund]
        base = drift / 252 + vol / np.sqrt(252) * _shocks(f"spp{fund}", n)[:, 0]
        nav_return = np.diff(np.log(nav))
        tail = min(len(nav_return), n - 1 - w0)
        base[w0 + 1:w0 + 1 + tail] = nav_return[:tail]
        base[0] = 0.0
        house_level = None
        for a, definition in enumerate(afps.afps()):
            key = definition["key"]
            if fund not in afps.funds_of(key):
                continue
            noise = 0 if key == house else 0.15 * vol / np.sqrt(252) * _shocks(f"spp{key}{fund}", n)[:, 0]
            level = (10 + 5 * fund + a) * np.exp(np.cumsum(base + noise))
            if key == house:
                house_level = level
                cuotas = np.full(n, nav[0] / level[w0])
            else:
                cuotas = np.full(n, (0.8 + 0.3 * a) * FUNDS[fund]["aum"] / level[w0])
            cur.execute(
                "SELECT sr.field, sr.series_id FROM series_registry sr "
                "JOIN dim_entity e ON e.entity_id = sr.entity_id "
                "WHERE e.procode = %s AND sr.source = %s",
                (afps.procode(key, fund), afps.SOURCE_SBS_SPP))
            ids = {r["field"]: r["series_id"] for r in cur.fetchall()}
            rows += _price_rows(ids["PX_LAST"], afps.SOURCE_SBS_SPP, grid, level)
            rows += _price_rows(ids["CUOTAS"], afps.SOURCE_SBS_SPP, grid, cuotas, book0)
            rows += _price_rows(ids["FONDO_SOLES"], afps.SOURCE_SBS_SPP, grid, cuotas * level, book0)

        # the FMS fund is the house's SPP fund entity (22_dim_portfolio.sql)
        cur.execute(
            "UPDATE dim_portfolio p SET parent_entity_id = e.entity_id FROM dim_entity e "
            "WHERE p.portfolio_id = %s AND e.procode = %s AND e.entity_type = 'fund'",
            (pid, afps.procode(house, fund)))
        cuota = house_level[w0] * nav / nav[0]           # runs one day past the SPP book
        cur.executemany(
            "INSERT INTO fact_portfolio_valuation (portfolio_id, date, source, valor_cuota, "
            "valor_cartera) VALUES (%s, %s, 'fms', %s, %s)",
            [(pid, d, c, v) for d, c, v in zip(days[t0:], cuota.tolist(), nav.tolist())])

    cur.executemany(INSERT_PRICE, rows)
    logger.info(f"SPP: {len(rows)} rows over {grid[0]}..{grid[-1]}")


# ---- benchmarks (the real definition + materialization code) --------------

def _load_benchmarks(conn, refs: dict) -> None:
    def spec(fund: int, basket: dict, effective: date, change_type: str, reason: str) -> dict:
        constituents = []
        for procode, weight in basket.items():
            c = {"label": procode.replace("SYN_IDX_", ""), "series": refs[procode], "weight": weight}
            if INDEX_FACTOR.get(procode, ("", "PEN"))[1] == "USD":
                c["fx_series"] = refs["USDPEN"]
            constituents.append(c)
        return {"procode": f"SPP_BENCH_F{fund}", "display_name": f"Benchmark Fondo {fund}",
                "version": {"effective_from": effective.isoformat(), "method": "fixed_weights",
                            "rebalance_frequency": "monthly", "change_type": change_type,
                            "reason": reason, "recorded_by": "seed_synthetic",
                            "constituents": constituents}}

    house = afps.house_afp()
    for fund, basket in BENCHMARKS.items():
        bench = definitions.define(conn, spec(fund, basket, BENCH_START, "initial",
                                              "Synthetic strategic allocation"))
        if fund == 2:                                    # a second version, for the changelog
            shifted = dict(basket, SYN_IDX_GLOBAL_EQ=35, SYN_IDX_LOCAL_BOND=30)
            definitions.define(conn, spec(fund, shifted, date(2025, 1, 2), "rebalance",
                                          "Synthetic review: +5 global equity, -5 local bonds"))
        cur = conn.cursor()
        cur.execute("SELECT entity_id FROM dim_entity WHERE procode = %s AND entity_type = 'fund'",
                    (afps.procode(house, fund),))
        definitions.assign(conn, bench["portfolio_id"], cur.fetchone()["entity_id"])
        summary = materialize(conn, bench["portfolio_id"])
        logger.info(f"SPP_BENCH_F{fund}: {summary}")


# ---- operations: job runs and scheduler heartbeats -------------------------

def _load_operations(conn, last_day: date) -> None:
    cur = conn.cursor()
    jobs = yaml.safe_load((CONFIG_DIR / "schedules.yaml").read_text(encoding="utf-8"))["jobs"]
    now = datetime.now(timezone.utc)
    run_days = reporting_days_in_range(last_day - timedelta(days=14), last_day)
    special = {"dividends_bloomberg": ("error", "Synthetic failure: terminal not logged in"),
               "acquire_lva": ("running", None)}
    machines: dict[str, list[str]] = {}
    for job_id, job in jobs.items():
        machines.setdefault(job["machine"], []).append(job_id)
        for day in run_days:
            started = datetime(day.year, day.month, day.day, 15, 0, tzinfo=timezone.utc) + timedelta(days=1)
            cur.execute(
                "INSERT INTO job_runs (job_id, machine_id, run_date, status, started_at, finished_at) "
                "VALUES (%s, %s, %s, 'success', %s, %s)",
                (job_id, job["machine"], day, started, started + timedelta(minutes=4)))
        if job_id in special:
            status, error = special[job_id]
            cur.execute(
                "INSERT INTO job_runs (job_id, machine_id, run_date, status, started_at, finished_at, "
                "error) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (job_id, job["machine"], last_day, status, now - timedelta(minutes=20),
                 None if status == "running" else now - timedelta(minutes=18), error))
    # ponytail: a heartbeat stamped in the future stays 'alive' without a
    # scheduler running; the second machine is left stale to show 'down'.
    for i, (machine, job_ids) in enumerate(sorted(machines.items())):
        seen = now + timedelta(days=3650) if i == 0 else now - timedelta(hours=5)
        cur.execute(
            "INSERT INTO scheduler_heartbeat (machine_id, started_at, last_seen, registered_jobs) "
            "VALUES (%s, %s, %s, %s)", (machine, now - timedelta(days=3), seen, ",".join(job_ids)))


# ---- main -----------------------------------------------------------------

def main() -> None:
    setup_logging("seed_synthetic")
    _reset()

    last_day = prev_reporting_day(date.today())
    days = reporting_days_in_range(PRICES_START, last_day)
    t0 = next(i for i, d in enumerate(days) if d >= POSITIONS_START)
    market = _market(days)
    secs = _universe(days, market)

    with get_connection() as conn:
        refs = _load_market(conn, days, market, secs)
        funds = _load_positions(conn, days, t0, market, secs)
        _load_spp(conn, days, t0, funds, prev_reporting_day(last_day))
        _load_benchmarks(conn, refs)
        _load_operations(conn, last_day)

    contribution.run_full(days[t0], last_day)
    contribution.check(days[t0], last_day)
    for fund in FUNDS:
        tracking_error.run_series(f"FONDO{fund}", f"SPP_BENCH_F{fund}", days[t0], last_day,
                                  freq="weekly")

    # the view must tie to the valuation: NAV was built as the sum of its parts
    with get_connection() as conn:
        gap = conn.execute("SELECT MAX(ABS(gap_pen)) AS g FROM vw_positions_recon").fetchone()["g"]
    assert gap < 1, f"positions do not tie to valor_cartera: worst gap {gap} PEN"
    logger.info(f"done: positions {days[t0]}..{last_day}, worst NAV gap {gap} PEN")


if __name__ == "__main__":
    main()
