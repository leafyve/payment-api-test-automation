-- FORCE makes both loads reach staging, including the identical replay.
COPY INTO payment_demo_staging
FROM @payment_demo_files
FILES = ('payment_records.csv')
FILE_FORMAT = (TYPE = CSV SKIP_HEADER = 1 DATE_FORMAT = 'YYYY-MM-DD')
ON_ERROR = ABORT_STATEMENT
FORCE = TRUE;
