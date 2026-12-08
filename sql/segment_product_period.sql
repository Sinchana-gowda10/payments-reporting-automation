-- segment_product_period.sql
-- Purpose : Revenue and volumes by segment x product for the reporting window AND the
--           comparison window side by side (feeds the segment x product pivot).
-- Shows   : conditional aggregation (SUM(CASE WHEN ...)) — a portable "pivot" technique.
-- Params  : :start, :end, :prev_start, :prev_end (YYYY-MM-DD)
SELECT
    c.segment,
    f.product,
    SUM(CASE WHEN f.txn_date BETWEEN :start AND :end
             THEN f.fee_revenue ELSE 0 END)            AS revenue_current,
    SUM(CASE WHEN f.txn_date BETWEEN :prev_start AND :prev_end
             THEN f.fee_revenue ELSE 0 END)            AS revenue_prior,
    SUM(CASE WHEN f.txn_date BETWEEN :start AND :end
             THEN f.volume_count ELSE 0 END)           AS volume_count_current,
    SUM(CASE WHEN f.txn_date BETWEEN :start AND :end
             THEN f.volume_value ELSE 0 END)           AS volume_value_current
FROM fact_payments AS f
INNER JOIN dim_clients AS c ON c.client_id = f.client_id
WHERE f.txn_date BETWEEN :start AND :end
   OR f.txn_date BETWEEN :prev_start AND :prev_end
GROUP BY c.segment, f.product
ORDER BY c.segment, f.product;
