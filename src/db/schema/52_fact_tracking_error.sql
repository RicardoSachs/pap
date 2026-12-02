-- 52_fact_tracking_error.sql
-- ---------------------------------------------------------------
-- fact_tracking_error: the history of the ex-ante tracking error of
-- a fund against a benchmark, one number per date and estimator.
-- Written by src/pipelines/analytics/tracking_error/run.py::run_series
-- (CLI scripts/run_tracking_error.py --from/--to, or the Risk page).
--
-- Each row is ROLLING ex-ante: the weights of `date` (fund and
-- benchmark) against the covariance of the window_days daily returns
-- ending on `date`. Only the totals are stored; the per-asset detail
-- of a date is recomputed on demand.
--
-- Grain: (portfolio_id, benchmark_portfolio_id, date, window_days,
-- halflife_days). The estimator is IN the key so an equal-weighted
-- and an EWMA series of the same pair coexist. halflife_days = 0
-- means equal weights (NULL cannot sit in a primary key).
--
-- Upsert policy: ON CONFLICT DO UPDATE. A recomputation overwrites:
-- the stored number is the current best estimate for that date, not
-- what was known on it. A restated price or a late dividend factor
-- therefore moves history on the next run.
--
-- DOUBLE PRECISION: analytical fact, no cent-exact reconciliation.
-- ---------------------------------------------------------------

CREATE TABLE IF NOT EXISTS fact_tracking_error (
    portfolio_id            INTEGER NOT NULL REFERENCES dim_portfolio (portfolio_id),
    benchmark_portfolio_id  INTEGER NOT NULL REFERENCES dim_portfolio (portfolio_id),
    date                    DATE    NOT NULL,
    window_days             INTEGER NOT NULL,
    halflife_days           NUMERIC(8, 2) NOT NULL DEFAULT 0,   -- 0 = equal weights

    te                      DOUBLE PRECISION NOT NULL,          -- annualised, fraction
    te_zero_vol             DOUBLE PRECISION NOT NULL,          -- non-'full' names removed
    coverage                DOUBLE PRECISION,                   -- |active| on 'full' names / total |active|
    w_port_sum              DOUBLE PRECISION,                   -- NAV seen by the model
    n_assets                INTEGER,

    loaded_at               TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (portfolio_id, benchmark_portfolio_id, date, window_days, halflife_days)
);

CREATE INDEX IF NOT EXISTS idx_fact_tracking_error_date
    ON fact_tracking_error (date);
