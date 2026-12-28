-- 22_dim_portfolio.sql
-- ---------------------------------------------------------------
-- dim_portfolio: one row per (internal_code, source).
--
-- A "portfolio" here is anything that holds positions:
--   - own_account       (FMS-sourced accounts we manage)
--   - regulator_filing  (SBS-sourced filings from peer institutions)
--   - etf               (Bloomberg or scraped ETF holdings)
--   - benchmark         (hand-made composite indices, source 'model';
--                        definitions in dim_benchmark_version, facts
--                        from src/pipelines/analytics/benchmark/)
--
-- The same logical portfolio coming from two sources is two rows
-- (different source values). parent_entity_id links ETF and benchmark
-- portfolios back to their dim_entity row so price + holdings can be
-- joined. An FMS own account uses it the same way: its entity is the
-- house's SPP fund (SPP_<HOUSE>_F<n>), the one that carries its valor
-- cuota from the SBS. The Benchmarks panel follows that link to read the
-- FMS valor cuota on the days the SBS has not published yet
-- (web/api/services/benchmarks.py::_fms_tail). The seed loader does not
-- set it (ON CONFLICT DO NOTHING); it is set once per fund by hand:
--
--   UPDATE dim_portfolio p
--      SET parent_entity_id = e.entity_id, updated_at = CURRENT_TIMESTAMP
--     FROM dim_entity e
--    WHERE p.source = 'fms' AND p.portfolio_type = 'own_account'
--      AND p.procode = '<CodigoFondo>'
--      AND e.procode = 'SPP_<HOUSE>_F<n>' AND e.entity_type = 'fund';
--
-- Status reuses the standard lifecycle:
--   backfill-pending | active | suspended | inactive | error-hold
-- ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS dim_portfolio (
    portfolio_id     INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    procode          TEXT NOT NULL,
    source           TEXT NOT NULL,            -- fms | sbs | bloomberg | model
    portfolio_type   TEXT NOT NULL,            -- own_account | regulator_filing | etf | benchmark
    display_name     TEXT,
    base_currency    TEXT,
    parent_entity_id INTEGER,                  -- links ETFs back to dim_entity
    status           TEXT NOT NULL DEFAULT 'active',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    UNIQUE (procode, source),
    FOREIGN KEY (parent_entity_id) REFERENCES dim_entity (entity_id)
);

CREATE INDEX IF NOT EXISTS ix_dim_portfolio_source
    ON dim_portfolio (source);

CREATE INDEX IF NOT EXISTS ix_dim_portfolio_status
    ON dim_portfolio (status);

CREATE INDEX IF NOT EXISTS ix_dim_portfolio_parent
    ON dim_portfolio (parent_entity_id);
