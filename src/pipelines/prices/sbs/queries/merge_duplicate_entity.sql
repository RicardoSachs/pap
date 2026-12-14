-- src/pipelines/prices/sbs/queries/merge_duplicate_entity.sql
-- =============================================================
-- Repair: one real security registered as TWO entities - an
-- SBS-discovered one (has a codigo_sbs, reached Bloomberg through the
-- '/isin/<ISIN>' bridge) and a second one with no codigo_sbs that
-- carries the same ISIN and the same real Bloomberg ticker. The second
-- one ("dup") is folded into the SBS one ("keep").
--
-- Why keep the SBS entity: holdings and contribution resolve through
-- codigo_sbs, so the large facts already sit on it. Why it takes the
-- dup's procode: the dup is normally the curated one (seeds / tablero),
-- and the next onboard looks entities up by (procode, entity_type) - if
-- the curated procode disappeared, onboard would recreate the dup.
-- This is the same end state bootstrap's ISIN adoption produces.
--
-- This file has two statements. Run them separately in DBeaver.
--
-- STATEMENT 1 (read-only) - the scan. Every ISIN or real ticker owned
-- by more than one entity, one row per owner. Read it as:
--   one owner with codigos_sbs, one without, both rows of the pair
--     (isin + parsekyable)          -> statement 2 merges it
--   both owners with codigos_sbs    -> re-code or second listing:
--                                      merge_recode.sql, or leave alone
--   only the ISIN or only the ticker shared, different entity_type,
--   or three or more owners         -> by hand; statement 2 skips them
--
-- STATEMENT 2 - the merge. A pair qualifies when the two entities share
-- an ISIN (isin/internal) AND a real ticker (parsekyable/bloomberg, not
-- the '/isin/' form), have the same entity_type, exactly one of them
-- has a codigo_sbs, and the dup matches no other SBS entity.
-- Per pair, in its own sub-transaction:
--   1. series: the dup's series move to keep with their series_id, so
--      fact_prices and benchmark_constituent follow untouched. Where
--      both have the same (field, source) the dup's copy survives: it
--      takes the dates only keep's copy has and the benchmark baskets
--      that point at keep's copy, then keep's copy is dropped. A basket
--      version holding BOTH copies collides on its key and is a SKIP -
--      its two weights have to be combined by hand;
--   2. adjustment factors: moved, identical keys dropped;
--   3. model positions, positions, contribution, benchmark assignment,
--      dim_portfolio.parent_entity_id, X-ISIN parent hints: repointed;
--   4. identifiers: folded into keep as aliases (primary only where
--      keep has no current value for that id_type/source);
--   5. the dup's dim_security (+ extensions) and dim_entity rows are
--      deleted; keep takes the dup's procode and name unless the dup's
--      procode is itself an 'SBS_' one.
-- A key collision or a leftover reference rolls that pair back and
-- reports it as SKIP with the Postgres message - those need a human.
--
-- Usage (DBeaver, office DB):
--   1. run statement 1, review.
--   2. run statement 2 as is (v_apply FALSE): lists what it would do.
--      Notices are in the Output tab (Ctrl+Shift+O).
--   3. set v_apply TRUE and run again. One transaction.
--   4. run statement 1 again: the merged pairs are gone.
-- No backfill is needed: no SBS series is touched.
-- =============================================================

-- ---- STATEMENT 1: scan ---------------------------------------
WITH shared AS (
    SELECT id_type, source, id_value
    FROM dim_entity_identifiers
    WHERE (id_type = 'isin' AND source = 'internal')
       OR (id_type = 'parsekyable' AND source = 'bloomberg' AND id_value NOT LIKE '/isin/%')
    GROUP BY id_type, source, id_value
    HAVING COUNT(DISTINCT entity_id) > 1
)
SELECT sh.id_type, sh.id_value,
       e.entity_id, e.procode, e.entity_type, e.name, e.created_at,
       (SELECT string_agg(id_value, ', ') FROM dim_entity_identifiers
         WHERE entity_id = e.entity_id AND id_type = 'codigo_sbs')   AS codigos_sbs,
       (SELECT string_agg(id_value, ', ') FROM dim_entity_identifiers
         WHERE entity_id = e.entity_id AND id_type = 'parsekyable')  AS parsekyables,
       (SELECT string_agg(field || '/' || source, ', ') FROM series_registry
         WHERE entity_id = e.entity_id)                              AS series,
       (SELECT COUNT(*) FROM fact_positions_securities
         WHERE security_entity_id = e.entity_id)                     AS position_rows
FROM shared sh
JOIN dim_entity_identifiers i
  ON  i.id_type = sh.id_type AND i.source = sh.source AND i.id_value = sh.id_value
JOIN dim_entity e ON e.entity_id = i.entity_id
ORDER BY sh.id_type, sh.id_value, e.entity_id;


-- ---- STATEMENT 2: merge --------------------------------------
DO $$
DECLARE
    v_apply    BOOLEAN := FALSE;   -- <<< FALSE = list only, TRUE = merge
    r          RECORD;
    v_clash    TEXT;
    v_merged   INT := 0;
    v_skipped  INT := 0;
BEGIN
    FOR r IN
        WITH ids AS (
            SELECT entity_id, id_type, id_value
            FROM dim_entity_identifiers
            WHERE (id_type = 'isin' AND source = 'internal')
               OR (id_type = 'parsekyable' AND source = 'bloomberg' AND id_value NOT LIKE '/isin/%')
        ),
        sbs AS (
            SELECT DISTINCT entity_id FROM dim_entity_identifiers
            WHERE id_type = 'codigo_sbs' AND source = 'sbs'
        ),
        pairs AS (
            SELECT a.entity_id AS dup, b.entity_id AS keep,
                   MAX(a.id_value) FILTER (WHERE a.id_type = 'isin')        AS isin,
                   MAX(a.id_value) FILTER (WHERE a.id_type = 'parsekyable') AS ticker
            FROM ids a
            JOIN ids b ON b.id_type = a.id_type AND b.id_value = a.id_value
                      AND b.entity_id <> a.entity_id
            WHERE a.entity_id NOT IN (SELECT entity_id FROM sbs)
              AND b.entity_id     IN (SELECT entity_id FROM sbs)
            GROUP BY a.entity_id, b.entity_id
            HAVING COUNT(DISTINCT a.id_type) = 2
        )
        SELECT p.dup, p.keep, p.isin, p.ticker,
               d.procode AS dup_procode, d.name AS dup_name, k.procode AS keep_procode,
               COUNT(*) OVER (PARTITION BY p.dup) AS n_keep
        FROM pairs p
        JOIN dim_entity d ON d.entity_id = p.dup
        JOIN dim_entity k ON k.entity_id = p.keep
        WHERE d.entity_type = k.entity_type
        ORDER BY p.isin, p.dup, p.keep
    LOOP
        IF r.n_keep > 1 THEN
            v_skipped := v_skipped + 1;
            RAISE NOTICE 'SKIP  % (%) : entity % [%] matches % SBS entities (% among them) - second listings, merge by hand',
                r.isin, r.ticker, r.dup, r.dup_procode, r.n_keep, r.keep;
            CONTINUE;
        END IF;

        -- Series both entities carry: keep's copy is the one dropped.
        SELECT string_agg(k.field || '/' || k.source, ', ') INTO v_clash
        FROM series_registry k
        JOIN series_registry d
          ON d.entity_id = r.dup AND d.field = k.field AND d.source = k.source
        WHERE k.entity_id = r.keep;

        IF NOT v_apply THEN
            v_merged := v_merged + 1;
            RAISE NOTICE 'MERGE % (%) : entity % [%] -> into % [%]%',
                r.isin, r.ticker, r.dup, r.dup_procode, r.keep, r.keep_procode,
                COALESCE(' | series on both, folded into the dup''s copy: ' || v_clash, '');
            CONTINUE;
        END IF;

        BEGIN
            -- 1. Series. Where both carry (field, source), the dup's copy
            --    survives: it first takes the dates only keep's copy has
            --    and the baskets that point at keep's copy.
            INSERT INTO fact_prices (series_id, date, price, source)
            SELECT d.series_id, fp.date, fp.price, fp.source
            FROM series_registry k
            JOIN series_registry d
              ON d.entity_id = r.dup AND d.field = k.field AND d.source = k.source
            JOIN fact_prices fp ON fp.series_id = k.series_id
            WHERE k.entity_id = r.keep
            ON CONFLICT (series_id, date) DO NOTHING;

            UPDATE benchmark_constituent bc SET series_id = d.series_id
            FROM series_registry k
            JOIN series_registry d
              ON d.entity_id = r.dup AND d.field = k.field AND d.source = k.source
            WHERE k.entity_id = r.keep AND bc.series_id = k.series_id;
            UPDATE benchmark_constituent bc SET fx_series_id = d.series_id
            FROM series_registry k
            JOIN series_registry d
              ON d.entity_id = r.dup AND d.field = k.field AND d.source = k.source
            WHERE k.entity_id = r.keep AND bc.fx_series_id = k.series_id;

            DELETE FROM fact_prices
            WHERE series_id IN (
                SELECT k.series_id
                FROM series_registry k
                JOIN series_registry d
                  ON d.entity_id = r.dup AND d.field = k.field AND d.source = k.source
                WHERE k.entity_id = r.keep);
            DELETE FROM series_registry k
            USING series_registry d
            WHERE k.entity_id = r.keep AND d.entity_id = r.dup
              AND d.field = k.field AND d.source = k.source;
            UPDATE series_registry SET entity_id = r.keep WHERE entity_id = r.dup;

            -- 2. Adjustment factors (same ticker, so identical keys are the same factor).
            DELETE FROM fact_adjustment_factors d
            USING fact_adjustment_factors k
            WHERE d.entity_id = r.dup AND k.entity_id = r.keep
              AND k.date = d.date AND k.action_type = d.action_type AND k.source = d.source;
            UPDATE fact_adjustment_factors SET entity_id = r.keep WHERE entity_id = r.dup;

            -- 3. Everything else that points at the dup. A key collision
            --    here means both entities were live in the same portfolio
            --    on the same date: unique_violation, pair rolled back.
            UPDATE fact_positions_model      SET entity_id = r.keep          WHERE entity_id = r.dup;
            UPDATE fact_positions_securities SET security_entity_id = r.keep WHERE security_entity_id = r.dup;
            UPDATE fact_contribution
            SET security_entity_id = r.keep,
                position_key = CASE WHEN position_key = r.dup::TEXT
                                    THEN r.keep::TEXT ELSE position_key END
            WHERE security_entity_id = r.dup;
            UPDATE benchmark_assignment SET entity_id = r.keep        WHERE entity_id = r.dup;
            UPDATE dim_portfolio        SET parent_entity_id = r.keep WHERE parent_entity_id = r.dup;
            UPDATE dim_entity_identifiers SET id_value = r.keep::TEXT
            WHERE id_type = 'parent_entity_id' AND id_value = r.dup::TEXT;

            -- 4. Identifiers.
            INSERT INTO dim_entity_identifiers
                (entity_id, id_type, id_value, source, is_primary, first_seen_date, last_seen_date)
            SELECT r.keep, d.id_type, d.id_value, d.source,
                   d.is_primary AND NOT EXISTS (
                       SELECT 1 FROM dim_entity_identifiers k
                       WHERE k.entity_id = r.keep AND k.id_type = d.id_type
                         AND k.source = d.source AND k.is_primary),
                   d.first_seen_date, d.last_seen_date
            FROM dim_entity_identifiers d
            WHERE d.entity_id = r.dup
            ON CONFLICT (entity_id, id_type, source, id_value) DO UPDATE SET
                first_seen_date = LEAST(dim_entity_identifiers.first_seen_date,
                                        EXCLUDED.first_seen_date),
                last_seen_date  = GREATEST(dim_entity_identifiers.last_seen_date,
                                           EXCLUDED.last_seen_date);
            DELETE FROM dim_entity_identifiers WHERE entity_id = r.dup;

            -- 5. The dup itself, then its procode onto keep.
            DELETE FROM dim_security_equity
            WHERE security_id IN (SELECT security_id FROM dim_security WHERE entity_id = r.dup);
            DELETE FROM dim_security_fund
            WHERE security_id IN (SELECT security_id FROM dim_security WHERE entity_id = r.dup);
            DELETE FROM dim_security_bond
            WHERE security_id IN (SELECT security_id FROM dim_security WHERE entity_id = r.dup);
            DELETE FROM dim_security WHERE entity_id = r.dup;
            DELETE FROM dim_entity   WHERE entity_id = r.dup;

            IF r.dup_procode NOT LIKE 'SBS\_%' THEN
                UPDATE dim_entity
                SET procode = r.dup_procode, name = COALESCE(r.dup_name, name), updated_at = NOW()
                WHERE entity_id = r.keep;
            END IF;

            v_merged := v_merged + 1;
            RAISE NOTICE 'MERGED % (%) : entity % [%] -> into %',
                r.isin, r.ticker, r.dup, r.dup_procode, r.keep;
        EXCEPTION WHEN foreign_key_violation OR unique_violation THEN
            v_skipped := v_skipped + 1;
            RAISE NOTICE 'SKIP  % (%) : entity % -> %, nothing changed for it (%)',
                r.isin, r.ticker, r.dup, r.keep, SQLERRM;
        END;
    END LOOP;

    RAISE NOTICE '% pair(s) %, % skipped.',
        v_merged,
        CASE WHEN v_apply THEN 'merged' ELSE 'would be merged (v_apply is FALSE, nothing written)' END,
        v_skipped;
END $$;
