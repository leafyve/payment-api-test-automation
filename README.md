# Payment API Test Automation

A small FastAPI service backed by PostgreSQL and SQLAlchemy, with Alembic migrations and a pytest suite built around transaction behavior. The service uses simulated payments and synthetic data.

## Run on Windows

Use PowerShell, Python 3.12, and Docker Desktop with its Linux engine running.

```powershell
Set-Location (Join-Path $env:USERPROFILE 'Downloads\Internship Projects\payment-api-test-automation')
py -3.12 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-dev.txt

docker compose up -d --wait
$env:PAYMENT_DATABASE_URL = 'postgresql+psycopg://payment_demo:payment_demo@127.0.0.1:55432/payment_demo'
$env:PAYMENT_TEST_DATABASE_URL = $env:PAYMENT_DATABASE_URL
& $py -m alembic upgrade head
& $py -m pytest -q --junitxml=test-results/junit.xml
& $py -m uvicorn payment_api.api:create_app --factory --host 127.0.0.1 --port 8000
```

With Uvicorn still running, open a second PowerShell window and run the demo. Each run creates a fresh synthetic payment and prints both HTTP outcomes and the persisted refund history.

```powershell
Set-Location (Join-Path $env:USERPROFILE 'Downloads\Internship Projects\payment-api-test-automation')
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\demo.ps1
```

[Swagger UI](http://127.0.0.1:8000/docs) provides request and response schemas. Use Ctrl+C in the API terminal and `docker compose down` to stop the stack. The Compose volume retains the demo records.

## API and transitions

| Method and path | Input | Successful response |
| --- | --- | --- |
| `POST /payments` | `payment_id` UUID, `amount_minor`, `currency` | `201` with the payment. If a valid capture was waiting, the returned state is already `captured`. |
| `GET /payments/{payment_id}` | Payment UUID | `200` with amount, currency, state, and refunded balance. |
| `POST /webhooks/captures` | `event_id` UUID, `payment_id` UUID, `amount_minor`, `currency` | `200` for an applied capture, including an identical replay. `202` while waiting for the payment. |
| `POST /payments/{payment_id}/refunds` | `Idempotency-Key` header and `amount_minor` | `201` for a new refund. `200` with the original refund for the same payment, key, and amount. |
| `GET /payments/{payment_id}/refunds` | Payment UUID | `200` with refund records in posting order, or an empty array. |

Amounts are positive JSON integers from 1 to 999,999,999,999 in minor units. Currency is an explicit three-letter uppercase code. Capture currency and amount must match the payment. Refunds inherit the payment currency. The idempotency key is scoped to a payment and accepts 1 to 128 letters, digits, or `._:-` characters.

- A payment starts as `pending`. One full capture moves it to `captured`.
- A refund moves it to `partially_refunded` if balance remains or `refunded` if the cumulative refund amount equals the capture. A partial payment can receive further refunds up to its remaining balance. An identical retry works in every captured or refunded state.
- A capture inbox event is `pending`, `applied`, or `rejected`. On payment creation, the API processes pending events by receipt time and event ID. Mismatched or additional captures stay in the inbox with their rejection reason.

Error bodies for business and internal errors use `{"detail":{"code":"...","message":"..."}}`. FastAPI returns its standard `detail` array for validation errors.

| HTTP status | Error code or condition |
| --- | --- |
| `404` | `payment_not_found` for an unknown payment on inspection or refund. |
| `409` | `payment_exists`, `event_payload_conflict`, `capture_mismatch`, `already_captured`, `payment_not_captured`, `idempotency_conflict`, or `refund_limit_exceeded`. |
| `422` | Invalid or missing body fields, UUID, currency, or idempotency header. |
| `500` | `internal_error` for an unexpected request failure. |

## What the tests prove

Each PostgreSQL test applies the Alembic revision in a disposable schema. The HTTP tests use FastAPI's ASGI test client and access PostgreSQL through the real SQLAlchemy sessions. Independent SQL queries verify committed state. The PowerShell demo uses a running Uvicorn server over localhost.

| Scenario | Assertions |
| --- | --- |
| Duplicate webhook | Both responses return the same applied event. The inbox and capture ledger each have one row. |
| Out-of-order webhook | The API returns `202` and persists the pending event with zero captures. Payment creation applies it in the same transaction. Replay returns the applied event and the ledger still has one capture. |
| Concurrent refunds | Two separate backend sessions submit distinct 7,000-minor-unit refunds against 10,000 SGD minor units. One returns `201`; the other returns `409`. The payment balance and refund ledger both show exactly 7,000 refunded. |
| Failed transaction and retry | A fixture raises after PostgreSQL executes the first balance update. The API returns `500`. An independent connection sees a zero refund balance and an empty ledger. Retrying the same key creates one refund, and replay returns that record. |

The capture inbox uses a unique event ID and the capture ledger uses a unique payment ID. Payment creation and webhook delivery take the same transaction-scoped advisory lock for that payment ID, including when its row has yet to be created.

The refund handler locks the payment row with `SELECT … FOR UPDATE` before checking the idempotency key and remaining balance. The balance update and refund insert commit together. PostgreSQL enforces unique payment/key pairs and bounds the stored refunded amount with a check constraint.

In the concurrency test, an event pauses the first transaction immediately after its balance update. A second event signals that another backend session is about to query the same payment. The test queries `pg_blocking_pids` from a third connection and releases the first transaction only when PostgreSQL reports it blocking the second. Under Read Committed, the waiting request then sees 3,000 minor units remaining. Temporarily removing `FOR UPDATE` made both requests return `201`, and the test failed as expected. The lock was restored and the suite passed. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html)

## Results

| Check | Observed result on 6 December 2026 |
| --- | --- |
| Local pytest | **10 passed** on Windows with Python 3.12 and PostgreSQL 17.12. Eight HTTP tests, one PostgreSQL export test, and one file reconciliation test. JUnit recorded zero failures, errors, and skips. FastAPI and Starlette emitted two dependency deprecation warnings. |
| Local PowerShell demo | `refund-a` returned `201` and `refund-b` returned `409 refund_limit_exceeded`. The demo read one SGD 70.00 refund and SGD 30.00 remaining. Either request may win a fresh race. |
| Hosted GitHub Actions | **10 passed** on the GitHub-hosted Ubuntu runner with a PostgreSQL 17 service. The downloaded `postgres-junit` artifact recorded zero failures, errors, and skips. [Verified run](https://github.com/leafyve/payment-api-test-automation/actions/runs/47618984728) · [Workflow history](https://github.com/leafyve/payment-api-test-automation/actions/workflows/integration.yml) |
| Snowflake | Export and replay verified locally. An authorized Snowflake connection was unavailable, so live warehouse execution is pending. |

Local evidence is in `test-results/junit.xml`, `test-results/demo.txt`, and `test-results/reporting/postgres_daily.csv`. These files are generated locally and ignored by Git.

## Snowflake reporting

While Compose PostgreSQL is running, export the two ledgers and reconcile the CSV against a separate PostgreSQL aggregate.

```powershell
Set-Location (Join-Path $env:USERPROFILE 'Downloads\Internship Projects\payment-api-test-automation')
$py = '.\.venv\Scripts\python.exe'
$env:PAYMENT_DATABASE_URL = 'postgresql+psycopg://payment_demo:payment_demo@127.0.0.1:55432/payment_demo'
& $py -m payment_api.reporting export --output-dir test-results/reporting
& $py -m payment_api.reporting reconcile --output-dir test-results/reporting
Get-Content test-results\reporting\postgres_daily.csv
```

The exporter reads both outputs from one read-only repeatable-read snapshot. Each capture uses `capture:<event UUID>` and each refund uses `refund:<refund UUID>`. The ledger timestamp determines its UTC calendar date. For each UTC date and currency, sum captured minor units and sum refunded minor units, filling missing sides with zero. Net is captured minus refunded. A refund on a later date can make that date's net negative. Currencies are reported independently.

Two local demo runs exported four records. Replaying the same CSV preserved four unique IDs and reconciled one SGD row for `2026-12-06` with **20,000 captured, 14,000 refunded, and 6,000 net** minor units. The deterministic [fixtures](tests/fixtures) also cover the UTC date boundary, a refund-only date/currency combination, a second currency, and exclusion of pending webhook events. A DuckDB cross-check of the conflict query, merge and daily SQL with those fixtures observed four facts and three matching daily rows after both loads, with staging growing from four to eight rows.

For the live run, use an authorized Snowflake [named connection profile](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-connect#connecting-using-the-connections-toml-file) whose role has warehouse, database, and schema access and permission to create a stage in the sandbox schema.

```powershell
& $py -m pip install -r requirements-snowflake.txt
& $py -m payment_api.snowflake_verify --connection payment_demo --output-dir test-results/reporting
```

The runner creates session-scoped tables and an internal stage, uploads the CSV with `PUT`, then runs the [Snowflake SQL scripts](snowflake) in order. It forces `COPY INTO` twice so both loads reach staging. It checks for conflicting copies of the same ID and collapses identical source rows before the insert-only `MERGE`. The second merge must insert zero rows. After each merge, the runner checks the fact count and every daily total against PostgreSQL. A successful live run writes `snowflake_daily.csv`. Stage creation, upload, both Snowflake loads and merges, and the warehouse reconciliation still need that live run. [Snowflake COPY INTO](https://docs.snowflake.com/en/sql-reference/sql/copy-into-table) · [Snowflake MERGE](https://docs.snowflake.com/en/sql-reference/sql/merge)
