-- raw_clients.sql
-- Purpose : Extract the RAW client master (may contain duplicates / missing regions).
-- Grain   : one row per client record
SELECT
    client_id,
    client_name,
    segment,
    region,
    industry,
    onboard_date,
    relationship_manager
FROM clients;
