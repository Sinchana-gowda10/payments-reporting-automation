-- new_clients_by_month.sql
-- Purpose : New client onboardings per month and segment, with a running total.
-- Shows   : GROUP BY, cumulative SUM() OVER (PARTITION BY ... ORDER BY ...).
-- Params  : :start, :end (YYYY-MM-DD)
WITH onboarded AS (
    SELECT
        SUBSTR(onboard_date, 1, 7) AS month,
        segment,
        COUNT(*)                   AS new_clients
    FROM dim_clients
    WHERE onboard_date BETWEEN :start AND :end
    GROUP BY SUBSTR(onboard_date, 1, 7), segment
)
SELECT
    month,
    segment,
    new_clients,
    SUM(new_clients) OVER (PARTITION BY segment ORDER BY month) AS cumulative_new_clients
FROM onboarded
ORDER BY month, segment;
