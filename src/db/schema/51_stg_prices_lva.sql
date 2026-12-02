-- 51_stg_prices_lva.sql
-- ---------------------------------------------------------------
-- Staging table for the LVA fixed income indices (peru.lvaindices.com).
--
-- Grain: one row per (ticker, date, load). The WHOLE published table
-- is staged, every index LVA lists, although only the tickers named in
-- config/pipelines.yaml (prices.lva.tickers) have series and reach
-- fact_prices: adding a ticker later is then a re-run over files
-- already on disk, not a new scrape.
--
-- Replace semantics: a run deletes the dates it brings and inserts
-- them again, so there is one copy per date and the file is the truth
-- (same as the SBS feeds).
--
-- `channel` says where the row came from:
--   'daily_csv'    data/raw/lva/diarios/Indices_RF_PE_<yyyymmdd>.csv,
--                  written by src/scrapers/lva.py. No `moneda`.
--   'history_xml'  the SpreadsheetML exports under
--                  data/raw/lva/historicos. No `spread`.
--
-- Column names are LVA's own headers, lowercased and unaccented.
-- Loaded by src/pipelines/prices/lva/extract.py.
-- ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS stg_prices_lva (
    -- Index identity
    ticker       TEXT NOT NULL,
    nombre       TEXT,
    familia      TEXT,
    quiebre      TEXT,
    moneda       TEXT,

    -- Daily figures
    indice       DOUBLE PRECISION,   -- index level
    retorno      DOUBLE PRECISION,   -- day-to-day return (DTD)
    tir          DOUBLE PRECISION,   -- yield
    cupon        DOUBLE PRECISION,
    monto        DOUBLE PRECISION,
    plazo        DOUBLE PRECISION,
    duracion     DOUBLE PRECISION,
    emisiones    INTEGER,            -- number of issues in the index
    precio       DOUBLE PRECISION,
    spread       DOUBLE PRECISION,

    -- Pipeline metadata
    channel      TEXT,
    date         DATE NOT NULL,
    loaded_at    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (ticker, date, loaded_at)
);

CREATE INDEX IF NOT EXISTS idx_stg_prices_lva_date
    ON stg_prices_lva (date);
