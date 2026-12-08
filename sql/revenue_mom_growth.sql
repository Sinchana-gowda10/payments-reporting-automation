-- revenue_mom_growth.sql
-- Purpose : Total monthly fee revenue with month-over-month and year-over-year growth.
-- Shows   : CTE (WITH ...), window function LAG() to look back 1 and 12 months,
--           3-month moving average with a window frame.
-- Params  : :end  (YYYY-MM-DD)
WITH monthly AS (
    SELECT
        SUBSTR(txn_date, 1, 7)    AS month,
        SUM(fee_revenue)          AS revenue,
        SUM(volume_count)         AS volume_count,
        SUM(volume_value)         AS volume_value
    FROM fact_payments
    WHERE txn_date <= :end
    GROUP BY SUBSTR(txn_date, 1, 7)
),
with_lags AS (
    SELECT
        month,
        revenue,
        volume_count,
        volume_value,
        LAG(revenue, 1)  OVER (ORDER BY month) AS prev_month_revenue,
        LAG(revenue, 12) OVER (ORDER BY month) AS prev_year_revenue,
        AVG(revenue)     OVER (ORDER BY month ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)
                                               AS revenue_3m_avg
    FROM monthly
)
SELECT
    month,
    revenue,
    volume_count,
    volume_value,
    prev_month_revenue,
    prev_year_revenue,
    revenue_3m_avg,
    CASE WHEN prev_month_revenue > 0
         THEN (revenue - prev_month_revenue) * 100.0 / prev_month_revenue END AS mom_growth_pct,
    CASE WHEN prev_year_revenue > 0
         THEN (revenue - prev_year_revenue) * 100.0 / prev_year_revenue END  AS yoy_growth_pct
FROM with_lags
ORDER BY month;
