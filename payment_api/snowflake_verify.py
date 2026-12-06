import argparse
from pathlib import Path

from payment_api.reporting import (
    DAILY_COLUMNS,
    RECORDS_FILE,
    expected_daily,
    reconcile_export,
    verify_daily,
    write_csv,
)

SQL = Path(__file__).resolve().parent.parent / "snowflake"


def verify(connection_name: str, directory: Path):
    from snowflake.connector import connect

    source = directory / RECORDS_FILE
    count, _ = reconcile_export(directory, (source,))
    if count == 0:
        raise ValueError(
            "Export at least one synthetic record before running the live replay."
        )
    expected = expected_daily(directory)

    with (
        connect(connection_name=connection_name, autocommit=True) as conn,
        conn.cursor() as cursor,
    ):
        with (SQL / "00_setup.sql").open(encoding="utf-8") as setup:
            list(conn.execute_stream(setup))

        with source.open("rb") as data:
            cursor.execute(
                "PUT file://ignored/payment_records.csv @payment_demo_files AUTO_COMPRESS=FALSE",
                file_stream=data,
            ).fetchall()

        for attempt in (1, 2):
            cursor.execute((SQL / "01_copy.sql").read_text(encoding="utf-8")).fetchall()
            staged = cursor.execute(
                "SELECT COUNT(*) FROM payment_demo_staging"
            ).fetchone()[0]
            if staged != attempt * count:
                raise ValueError(
                    f"Load {attempt} produced {staged} staging rows, expected {attempt * count}."
                )
            conflicts = cursor.execute(
                (SQL / "02_check_conflicts.sql").read_text(encoding="utf-8")
            ).fetchall()
            if conflicts:
                raise ValueError(f"Conflicting staged record IDs: {conflicts}")

            inserted = cursor.execute(
                (SQL / "03_merge.sql").read_text(encoding="utf-8")
            ).fetchone()[0]
            facts = cursor.execute(
                "SELECT COUNT(*) FROM payment_demo_records"
            ).fetchone()[0]
            if facts != count or inserted != (count if attempt == 1 else 0):
                raise ValueError(
                    f"Unexpected merge result on load {attempt}: {inserted} inserts, {facts} records."
                )

            query = (SQL / "04_daily_report.sql").read_text(encoding="utf-8")
            totals = [
                (str(day), currency, captured, refunded, net)
                for day, currency, captured, refunded, net in cursor.execute(query)
            ]
            verify_daily(expected, totals)
            print(
                f"Snowflake load {attempt}: {staged} staged, {inserted} inserted, {facts} facts. Totals match."
            )

    write_csv(directory / "snowflake_daily.csv", DAILY_COLUMNS, totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Verify Snowflake loading and replay against PostgreSQL"
    )
    parser.add_argument(
        "--connection",
        required=True,
        help="Authorized Snowflake connections.toml profile",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="Directory with a PostgreSQL export",
    )
    args = parser.parse_args()
    verify(args.connection, args.output_dir)
