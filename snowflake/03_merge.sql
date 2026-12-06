MERGE INTO payment_demo_records AS target
USING (
    SELECT DISTINCT record_id, payment_id, kind, currency, amount_minor, occurred_on_utc
    FROM payment_demo_staging
) AS source
ON target.record_id = source.record_id
WHEN NOT MATCHED THEN INSERT (
    record_id, payment_id, kind, currency, amount_minor, occurred_on_utc
) VALUES (
    source.record_id, source.payment_id, source.kind, source.currency,
    source.amount_minor, source.occurred_on_utc
);
