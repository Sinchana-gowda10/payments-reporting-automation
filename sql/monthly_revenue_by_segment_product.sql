-- monthly_revenue_by_segment_product.sql
-- Purpose : Monthly fee revenue and volumes by segment x product (feeds trend charts,
--           the reconciliation and the Excel pivot sheets).
-- Source  : curated layer (fact_payments JOIN dim_clients) — already validated.
-- Shows   : INNER JOIN, GROUP BY, aggregate functions.
-- Params  : :end  (YYYY-MM-DD) — ignore anything after the reporting as-of date
SELECT
    SUBSTR(f.txn_date, 1, 7)      AS month,          -- 'YYYY-MM'
    c.segment,
    f.product,
    COUNT(*)                      AS txn_rows,
    SUM(f.volume_count)           AS volume_count,
    SUM(f.volume_value)           AS volume_value,
    SUM(f.fee_revenue)            AS fee_revenue
FROM fact_payments AS f
INNER JOIN dim_clients AS c
        ON c.client_id = f.client_id
WHERE f.txn_date <= :end
GROUP BY SUBSTR(f.txn_date, 1, 7), c.segment, f.product
ORDER BY month, c.segment, f.product;
