-- 53_fact_tracking_error_beta.sql
-- ---------------------------------------------------------------
-- Adds the fund's ex-ante beta to the benchmark to
-- fact_tracking_error (schema 52). Same grain, same run, same
-- covariance as `te`: beta = port' S bench / bench' S bench, with the
-- weights of `date` and the window ending on it.
--
-- Nullable: rows stored before this column stay NULL until the
-- history of their range is recomputed (the upsert overwrites).
-- ---------------------------------------------------------------

ALTER TABLE fact_tracking_error
    ADD COLUMN IF NOT EXISTS beta DOUBLE PRECISION;
