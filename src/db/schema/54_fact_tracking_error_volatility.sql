-- 54_fact_tracking_error_volatility.sql
-- ---------------------------------------------------------------
-- Adds the absolute ex-ante volatility of the fund and of the
-- benchmark to fact_tracking_error (schema 52). Same grain, same run,
-- same covariance as `te`: vol = sqrt(port' S port), vol_bench =
-- sqrt(bench' S bench), annualised fractions in PEN.
--
-- Nullable: rows stored before these columns stay NULL until the
-- history of their range is recomputed (the upsert overwrites).
-- ---------------------------------------------------------------

ALTER TABLE fact_tracking_error
    ADD COLUMN IF NOT EXISTS vol DOUBLE PRECISION;

ALTER TABLE fact_tracking_error
    ADD COLUMN IF NOT EXISTS vol_bench DOUBLE PRECISION;
