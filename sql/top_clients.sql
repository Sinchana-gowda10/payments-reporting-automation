-- top_clients.sql
-- Purpose : Top-N clients by fee revenue in the reporting window, with their rank,
--           share of total revenue and the change vs the prior window.
-- Shows   : two CTEs, LEFT JOIN, RANK() and SUM() OVER () window functions.
-- Params  : :start, :end            reporting window (inclusive, YYYY-MM-DD)
--           :prev_start, :prev_end  comparison window
--           :top_n                  number of clients to return
WITH current_period AS (
    SELECT client_id,
           SUM(fee_revenue)  AS revenue,
           SUM(volume_value) AS volume_value,
           COUNT(DISTINCT product) AS products_used
    FROM fact_payments
    WHERE txn_date BETWEEN :start AND :end
    GROUP BY client_id
),
prior_period AS (
    SELECT client_id, SUM(fee_revenue) AS prior_revenue
    FROM fact_payments
    WHERE txn_date BETWEEN :prev_start AND :prev_end
    GROUP BY client_id
),
ranked AS (
    SELECT
        cp.client_id,
        c.client_name,
        c.segment,
        c.region,
        c.relationship_manager,
        cp.revenue,
        cp.volume_value,
        cp.products_used,
        pp.prior_revenue,
        RANK() OVER (ORDER BY cp.revenue DESC)              AS revenue_rank,
        cp.revenue * 100.0 / SUM(cp.revenue) OVER ()        AS share_of_total_pct
    FROM current_period AS cp
    INNER JOIN dim_clients  AS c  ON c.client_id  = cp.client_id
    LEFT  JOIN prior_period AS pp ON pp.client_id = cp.client_id
)
SELECT *
FROM ranked
WHERE revenue_rank <= :top_n
ORDER BY revenue_rank;
