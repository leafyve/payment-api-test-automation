WITH totals AS (
    SELECT
        occurred_on_utc AS day_utc,
        currency,
        SUM(IFF(kind = 'capture', amount_minor, 0)) AS captured_minor,
        SUM(IFF(kind = 'refund', amount_minor, 0)) AS refunded_minor
    FROM payment_demo_records
    GROUP BY occurred_on_utc, currency
)
SELECT day_utc, currency, captured_minor, refunded_minor,
       captured_minor - refunded_minor AS net_minor
FROM totals
ORDER BY day_utc, currency;
