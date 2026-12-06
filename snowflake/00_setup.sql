CREATE TEMPORARY STAGE payment_demo_files;

CREATE TEMPORARY TABLE payment_demo_staging (
    record_id VARCHAR NOT NULL,
    payment_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    currency VARCHAR(3) NOT NULL,
    amount_minor NUMBER(12, 0) NOT NULL,
    occurred_on_utc DATE NOT NULL
);

CREATE TEMPORARY TABLE payment_demo_records LIKE payment_demo_staging;
