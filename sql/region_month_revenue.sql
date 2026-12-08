-- region_month_revenue.sql
-- Purpose : Fee revenue by region x month (feeds the region x month pivot in Excel),
--           with each region's share of that month's total.
-- Shows   : JOIN, GROUP BY, SUM() OVER (PARTITION BY ...) window function.
-- Params  : :start, :end (YYYY-MM-DD)
WITH region_month AS (
    SELECT
        SUBSTR(f.txn_date, 1, 7)  AS month,
        COALESCE(c.region, 'Unassigned') AS region,
        SUM(f.fee_revenue)        AS fee_revenue
    FROM fact_payments AS f
    INNER JOIN dim_clients AS c ON c.client_id = f.client_id
    WHERE f.txn_date BETWEEN :start AND :end
    GROUP BY SUBSTR(f.txn_date, 1, 7), COALESCE(c.region, 'Unassigned')
)
SELECT
    month,
    region,
    fee_revenue,
    fee_revenue * 100.0 / SUM(fee_revenue) OVER (PARTITION BY month) AS share_of_month_pct
FROM region_month
ORDER BY month, region;
