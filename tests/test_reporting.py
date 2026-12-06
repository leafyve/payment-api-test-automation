from pathlib import Path

import pytest
from sqlalchemy import text

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.postgres
def test_postgres_export_matches_utc_and_currency_fixtures_after_replay(
    engine, tmp_path
):
    from payment_api.reporting import export_snapshot, reconcile_export

    # Seed the isolated schema with deterministic timestamps around UTC midnight.
    with engine.connect() as conn, conn.begin():
        for statement in (FIXTURES / "report_seed.sql").read_text().split(";"):
            if statement.strip():
                conn.execute(text(statement))

        rows, totals = export_snapshot(conn, tmp_path)

    assert (rows, totals) == (4, 3)
    for name in ("payment_records.csv", "postgres_daily.csv"):
        assert (tmp_path / name).read_text() == (FIXTURES / name).read_text()
    assert reconcile_export(tmp_path, (tmp_path / "payment_records.csv",) * 2) == (4, 3)


def test_reconciliation_rejects_conflicting_replay_and_missing_money(tmp_path):
    from payment_api.reporting import reconcile_export

    for name in ("payment_records.csv", "postgres_daily.csv"):
        (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())

    source = tmp_path / "payment_records.csv"
    inconsistent = tmp_path / "inconsistent.csv"
    inconsistent.write_text(source.read_text().replace(",7000,", ",7001,"))
    with pytest.raises(ValueError, match="Conflicting record ID"):
        reconcile_export(tmp_path, (source, inconsistent))

    source.write_text("\n".join(source.read_text().splitlines()[:-1]) + "\n")
    with pytest.raises(ValueError, match="Daily totals differ"):
        reconcile_export(tmp_path, (source,))
