-- raw_transactions.sql
-- Purpose : Extract the RAW transactions table exactly as the source system holds it.
--           No filtering here on purpose — validation.py must see every bad row
--           (duplicates, nulls, negative fees, bad dates) so it can count and quarantine them.
-- Grain   : one row per transaction batch
SELECT
    txn_id,
    client_id,
    txn_date,
    product,
    volume_count,
    volume_value,
    fee_revenue
FROM transactions;
