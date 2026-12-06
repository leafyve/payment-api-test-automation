-- The loader requires zero rows here before merging immutable records.
SELECT record_id
FROM (
    SELECT DISTINCT record_id, payment_id, kind, currency, amount_minor, occurred_on_utc
    FROM payment_demo_staging
)
GROUP BY record_id
HAVING COUNT(*) > 1;
