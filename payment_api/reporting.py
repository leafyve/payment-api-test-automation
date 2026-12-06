import argparse
import csv
from collections import defaultdict
from pathlib import Path

from sqlalchemy import Connection, text

from payment_api.db import engine_from_env

RECORDS_FILE = "payment_records.csv"
DAILY_FILE = "postgres_daily.csv"
RECORD_COLUMNS = (
    "record_id",
    "payment_id",
    "kind",
    "currency",
    "amount_minor",
    "occurred_on_utc",
)
DAILY_COLUMNS = ("day_utc", "currency", "captured_minor", "refunded_minor", "net_minor")

EXPORT_SQL = text("""
    SELECT 'capture:' || event_id::text AS record_id, payment_id, 'capture' AS kind,
           currency, amount_minor, (occurred_at AT TIME ZONE 'UTC')::date AS occurred_on_utc
    FROM captures
    UNION ALL
    SELECT 'refund:' || id::text, payment_id, 'refund',
           currency, amount_minor, (occurred_at AT TIME ZONE 'UTC')::date
    FROM refunds
    ORDER BY record_id
""")

DAILY_SQL = text("""
    WITH captured AS (
        SELECT (occurred_at AT TIME ZONE 'UTC')::date AS day_utc, currency,
               SUM(amount_minor) AS captured_minor
        FROM captures
        GROUP BY 1, 2
    ), refunded AS (
        SELECT (occurred_at AT TIME ZONE 'UTC')::date AS day_utc, currency,
               SUM(amount_minor) AS refunded_minor
        FROM refunds
        GROUP BY 1, 2
    )
    SELECT day_utc, currency, COALESCE(captured_minor, 0) AS captured_minor,
           COALESCE(refunded_minor, 0) AS refunded_minor,
           COALESCE(captured_minor, 0) - COALESCE(refunded_minor, 0) AS net_minor
    FROM captured FULL JOIN refunded USING (day_utc, currency)
    ORDER BY day_utc, currency
""")


def write_csv(path, columns, rows):
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)


def export_snapshot(conn: Connection, directory: Path):
    records = conn.execute(EXPORT_SQL).all()
    totals = conn.execute(DAILY_SQL).all()
    directory.mkdir(parents=True, exist_ok=True)
    write_csv(directory / RECORDS_FILE, RECORD_COLUMNS, records)
    write_csv(directory / DAILY_FILE, DAILY_COLUMNS, totals)
    return len(records), len(totals)


def csv_rows(path, columns):
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.reader(source)
        if tuple(next(reader, ())) != columns:
            raise ValueError(f"Unexpected CSV columns in {path}")
        yield from reader


def expected_daily(directory: Path):
    return [
        (day, currency, int(captured), int(refunded), int(net))
        for day, currency, captured, refunded, net in csv_rows(
            directory / DAILY_FILE, DAILY_COLUMNS
        )
    ]


def verify_daily(expected, actual):
    if expected != actual:
        raise ValueError(
            f"Daily totals differ. PostgreSQL: {expected!r}. Report: {actual!r}."
        )


def reconcile_export(directory: Path, files: tuple[Path, ...]):
    records = {}
    for path in files:
        for row in csv_rows(path, RECORD_COLUMNS):
            record_id = row[0]
            if records.setdefault(record_id, row) != row:
                raise ValueError(f"Conflicting record ID: {record_id}")

    sums = defaultdict(lambda: {"capture": 0, "refund": 0})
    for _, _, kind, currency, amount, day in records.values():
        sums[day, currency][kind] += int(amount)

    totals = [
        (
            day,
            currency,
            amounts["capture"],
            amounts["refund"],
            amounts["capture"] - amounts["refund"],
        )
        for (day, currency), amounts in sorted(sums.items())
    ]
    verify_daily(expected_daily(directory), totals)
    return len(records), len(totals)


def main():
    parser = argparse.ArgumentParser(
        description="Export or reconcile the synthetic payment ledger"
    )
    parser.add_argument("command", choices=["export", "reconcile"])
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "export":
        engine = engine_from_env()
        try:
            with (
                engine.connect().execution_options(
                    isolation_level="REPEATABLE READ",
                    postgresql_readonly=True,
                ) as conn,
                conn.begin(),
            ):
                records, totals = export_snapshot(conn, args.output_dir)
        finally:
            engine.dispose()
        print(f"PostgreSQL export: {records} records and {totals} daily currency rows.")
    else:
        source = args.output_dir / RECORDS_FILE
        records, totals = reconcile_export(args.output_dir, (source, source))
        print(
            f"Local replay: {records} unique records and {totals} daily currency rows match PostgreSQL."
        )


if __name__ == "__main__":
    main()
