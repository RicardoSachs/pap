-- src/pipelines/prices/sbs/queries/merge_recode.sql
-- =============================================================
-- Repair: the inverse of split_dual_listing.sql. A RE-CODED instrument
-- (SBS renumbered it: old codigo_sbs stops, new one starts, same ISIN)
-- that discovery registered as TWO entities is folded back into one,
-- so its price history is one continuous series again.
--
-- How the twins appeared: the set-based backfill ran registration once
-- over a multi-year span, where the old code and its successor both
-- "appear in the file", and the coexistence test read that as a second
-- listing. discovery.py now compares priced-date windows in span mode
-- (RECODE_OVERLAP_DAYS), which stops new cases; this script heals the
-- ones already made. The backfill in step 3 cannot re-split a merged
-- pair (both codes are registered by then), with or without that fix.
--
-- What counts as a re-code here (everything else is left alone):
--   - the ISIN (id_type 'isin', source 'internal') is owned by exactly
--     two entities;
--   - their SBS price windows are sequential: the earlier one's last
--     priced date overlaps the later one's first by at most
--     v_max_overlap_days. Windows priced side by side = second listing
--     (use split_dual_listing.sql's world, not this one);
--   - the earlier entity ("twin") carries nothing but SBS series.
-- The later entity ("keep") survives: it holds the current code and,
-- normally, the Bloomberg series, enrichment and positions.
--
-- Per pair, in its own sub-transaction:
--   1. delete the twin's SBS prices and series (rebuilt in step 3);
--   2. move its codigo_sbs to keep as an ALIAS (keep's current code
--      stays primary), fold its isin / parsekyable observations into
--      keep's, drop the rest of its identifiers;
--   3. delete its dim_security (+ extensions) and dim_entity rows.
-- If anything still references the twin (positions, contribution,
-- model portfolios, benchmarks, adjustment factors) the foreign key
-- stops the delete, that pair is rolled back and reported as SKIP -
-- those need a human, because the survivor may be the wrong one.
--
-- Usage (DBeaver, office DB):
--   1. run as is (v_apply FALSE): lists every pair and what it would
--      do. Notices are in the Output tab (Ctrl+Shift+O). Review it.
--   2. set v_apply TRUE and run again. One transaction.
--   3. rebuild the history from staging - both codes now resolve to
--      the surviving entity, so its series gets the full span:
--        python scripts/backfill_sbs.py
--      (no --force: staged dates are not re-read.)
--
-- ISINs owned by three or more entities are not touched; find them:
--   SELECT id_value, array_agg(DISTINCT entity_id) FROM dim_entity_identifiers
--   WHERE id_type = 'isin' AND source = 'internal'
--   GROUP BY id_value HAVING COUNT(DISTINCT entity_id) > 2;
-- =============================================================

DO $$
DECLARE
    v_apply             BOOLEAN := FALSE;   -- <<< FALSE = list only, TRUE = merge
    v_max_overlap_days  INT     := 7;       -- keep equal to discovery.RECODE_OVERLAP_DAYS
    r          RECORD;
    v_overlap  INT;
    v_merged   INT := 0;
    v_skipped  INT := 0;
BEGIN
    FOR r IN
        WITH shared AS (
            SELECT id_value AS isin
            FROM dim_entity_identifiers
            WHERE id_type = 'isin' AND source = 'internal'
            GROUP BY id_value
            HAVING COUNT(DISTINCT entity_id) = 2
        ),
        ent AS (
            SELECT sh.isin, i.entity_id,
                   MIN(fp.date) AS first_px, MAX(fp.date) AS last_px
            FROM shared sh
            JOIN dim_entity_identifiers i
              ON  i.id_type = 'isin' AND i.source = 'internal' AND i.id_value = sh.isin
            LEFT JOIN series_registry sr ON sr.entity_id = i.entity_id AND sr.source = 'sbs'
            LEFT JOIN fact_prices fp     ON fp.series_id = sr.series_id
            GROUP BY sh.isin, i.entity_id
        )
        -- twin = the entity whose SBS prices stop first. Pairs where both
        -- stop on the same day, or one has no SBS prices, are not listed.
        SELECT a.isin, a.entity_id AS twin, b.entity_id AS keep,
               a.first_px AS twin_first, a.last_px AS twin_last,
               b.first_px AS keep_first, b.last_px AS keep_last
        FROM ent a
        JOIN ent b ON b.isin = a.isin AND b.entity_id <> a.entity_id
        WHERE a.last_px < b.last_px
        ORDER BY a.isin
    LOOP
        -- An entity can sit in two pairs (two shared ISINs); an earlier
        -- iteration may already have dissolved it.
        IF NOT EXISTS (SELECT 1 FROM dim_entity WHERE entity_id = r.twin)
           OR NOT EXISTS (SELECT 1 FROM dim_entity WHERE entity_id = r.keep) THEN
            CONTINUE;
        END IF;

        v_overlap := r.twin_last - r.keep_first + 1;
        IF v_overlap > v_max_overlap_days THEN
            v_skipped := v_skipped + 1;
            RAISE NOTICE 'SKIP  % : entities % [% .. %] and % [% .. %] priced side by side (% days) - second listing',
                r.isin, r.twin, r.twin_first, r.twin_last, r.keep, r.keep_first, r.keep_last, v_overlap;
            CONTINUE;
        END IF;

        IF EXISTS (SELECT 1 FROM series_registry WHERE entity_id = r.twin AND source <> 'sbs') THEN
            v_skipped := v_skipped + 1;
            RAISE NOTICE 'SKIP  % : entity % (the earlier code) carries non-SBS series - merge by hand',
                r.isin, r.twin;
            CONTINUE;
        END IF;

        IF NOT v_apply THEN
            v_merged := v_merged + 1;
            RAISE NOTICE 'MERGE % : entity % [% .. %] -> into % [% .. %]',
                r.isin, r.twin, r.twin_first, r.twin_last, r.keep, r.keep_first, r.keep_last;
            CONTINUE;
        END IF;

        BEGIN
            -- 1. The twin's SBS history; the backfill rebuilds it on keep.
            DELETE FROM fact_prices
            WHERE series_id IN (SELECT series_id FROM series_registry WHERE entity_id = r.twin);
            DELETE FROM series_registry WHERE entity_id = r.twin;

            -- 2. Identifiers. The old code becomes an alias of keep.
            UPDATE dim_entity_identifiers
            SET entity_id = r.keep, is_primary = FALSE
            WHERE entity_id = r.twin AND id_type = 'codigo_sbs' AND source = 'sbs';

            INSERT INTO dim_entity_identifiers
                (entity_id, id_type, id_value, source, is_primary, first_seen_date, last_seen_date)
            SELECT r.keep, id_type, id_value, source, FALSE, first_seen_date, last_seen_date
            FROM dim_entity_identifiers
            WHERE entity_id = r.twin AND id_type IN ('isin', 'parsekyable')
            ON CONFLICT (entity_id, id_type, source, id_value) DO UPDATE SET
                first_seen_date = LEAST(dim_entity_identifiers.first_seen_date,
                                        EXCLUDED.first_seen_date),
                last_seen_date  = GREATEST(dim_entity_identifiers.last_seen_date,
                                           EXCLUDED.last_seen_date);

            DELETE FROM dim_entity_identifiers WHERE entity_id = r.twin;

            -- 3. The twin itself.
            DELETE FROM dim_security_equity
            WHERE security_id IN (SELECT security_id FROM dim_security WHERE entity_id = r.twin);
            DELETE FROM dim_security_fund
            WHERE security_id IN (SELECT security_id FROM dim_security WHERE entity_id = r.twin);
            DELETE FROM dim_security_bond
            WHERE security_id IN (SELECT security_id FROM dim_security WHERE entity_id = r.twin);
            DELETE FROM dim_security WHERE entity_id = r.twin;
            DELETE FROM dim_entity   WHERE entity_id = r.twin;

            v_merged := v_merged + 1;
            RAISE NOTICE 'MERGED % : entity % -> into %', r.isin, r.twin, r.keep;
        EXCEPTION WHEN foreign_key_violation THEN
            v_skipped := v_skipped + 1;
            RAISE NOTICE 'SKIP  % : entity % is still referenced, nothing changed for it (%)',
                r.isin, r.twin, SQLERRM;
        END;
    END LOOP;

    RAISE NOTICE '% pair(s) %, % skipped.%',
        v_merged,
        CASE WHEN v_apply THEN 'merged' ELSE 'would be merged (v_apply is FALSE, nothing written)' END,
        v_skipped,
        CASE WHEN v_apply AND v_merged > 0
             THEN ' Now run: python scripts/backfill_sbs.py' ELSE '' END;
END $$;
