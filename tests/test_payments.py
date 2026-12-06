from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

pytestmark = pytest.mark.postgres


def create(client, payment_id, amount=10_000, currency="SGD"):
    return client.post(
        "/payments",
        json={"payment_id": payment_id, "amount_minor": amount, "currency": currency},
    )


def capture(client, payment_id, event_id, amount=10_000, currency="SGD"):
    return client.post(
        "/webhooks/captures",
        json={
            "event_id": event_id,
            "payment_id": payment_id,
            "amount_minor": amount,
            "currency": currency,
        },
    )


def refund(client, payment_id, key, amount=7_000):
    return client.post(
        f"/payments/{payment_id}/refunds",
        headers={"Idempotency-Key": key},
        json={"amount_minor": amount},
    )


@pytest.fixture
def captured(client):
    payment_id = str(uuid4())
    assert create(client, payment_id).status_code == 201
    assert capture(client, payment_id, str(uuid4())).status_code == 200
    return payment_id


def ledger(engine, payment_id):
    with engine.connect() as conn:
        payment = conn.execute(
            text("SELECT refunded_minor FROM payments WHERE id = :id"),
            {"id": payment_id},
        ).scalar_one()
        refunds = conn.execute(
            text("""SELECT idempotency_key, amount_minor, currency
                    FROM refunds WHERE payment_id = :id ORDER BY idempotency_key"""),
            {"id": payment_id},
        ).all()
    return payment, refunds


def test_duplicate_capture_webhook_returns_same_result_and_books_once(client, engine):
    payment_id, event_id = str(uuid4()), str(uuid4())
    created = create(client, payment_id)
    assert created.status_code == 201
    assert created.json()["status"] == "pending"

    first, replay = (capture(client, payment_id, event_id) for _ in range(2))
    assert first.status_code == replay.status_code == 200
    assert (
        first.json()
        == replay.json()
        == {
            "event_id": event_id,
            "payment_id": payment_id,
            "status": "applied",
            "reason": None,
        }
    )
    assert client.get(f"/payments/{payment_id}").json()["status"] == "captured"
    with engine.connect() as conn:
        assert conn.execute(
            text("""
            SELECT event_id::text, amount_minor, currency FROM captures WHERE payment_id = :id
        """),
            {"id": payment_id},
        ).all() == [(event_id, 10_000, "SGD")]
        assert conn.execute(
            text("""
            SELECT status FROM capture_events WHERE payment_id = :id
        """),
            {"id": payment_id},
        ).all() == [("applied",)]


def test_capture_is_persisted_until_its_payment_is_created(client, engine):
    payment_id, event_id = str(uuid4()), str(uuid4())
    result = capture(client, payment_id, event_id)
    assert result.status_code == 202
    assert result.json()["status"] == "pending"
    assert capture(client, payment_id, event_id).status_code == 202
    assert client.get(f"/payments/{payment_id}").status_code == 404
    with engine.connect() as conn:
        assert conn.execute(
            text("""
            SELECT status, amount_minor, currency FROM capture_events WHERE event_id = :id
        """),
            {"id": event_id},
        ).one() == ("pending", 10_000, "SGD")
        assert (
            conn.execute(
                text("""
            SELECT count(*) FROM captures WHERE payment_id = :id
        """),
                {"id": payment_id},
            ).scalar_one()
            == 0
        )

    created = create(client, payment_id)
    assert created.status_code == 201
    assert created.json()["status"] == "captured"
    assert capture(client, payment_id, event_id).json()["status"] == "applied"
    with engine.connect() as conn:
        assert conn.execute(
            text("""
            SELECT c.event_id::text, e.status
            FROM captures c JOIN capture_events e USING (event_id)
            WHERE c.payment_id = :id
        """),
            {"id": payment_id},
        ).all() == [(event_id, "applied")]


def test_concurrent_refunds_wait_on_same_payment_and_only_one_spends_balance(
    app, client, engine, captured
):
    first_has_written = Event()
    second_is_selecting = Event()
    release_first = Event()
    pids = {}

    def identify_lock_read(conn, cursor, statement, *_):
        if statement.startswith("SELECT") and "FROM payments" in statement:
            pid = cursor.connection.info.backend_pid
            if "first" not in pids:
                pids["first"] = pid
            else:
                pids["second"] = pid
                second_is_selecting.set()

    def pause_after_first_write(conn, cursor, statement, *_):
        if (
            statement.startswith("UPDATE payments")
            and cursor.connection.info.backend_pid == pids["first"]
        ):
            first_has_written.set()
            if not release_first.wait(15):
                raise TimeoutError("Test did not release the winning transaction")

    def request(key):
        with TestClient(app) as worker:
            return refund(worker, captured, key)

    event.listen(engine, "before_cursor_execute", identify_lock_read)
    event.listen(engine, "after_cursor_execute", pause_after_first_write)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            try:
                first = workers.submit(request, "first")
                assert first_has_written.wait(10), "First request did not write"
                second = workers.submit(request, "second")
                assert second_is_selecting.wait(10), (
                    "Second request did not attempt the row lock"
                )
                assert pids["first"] != pids["second"]

                # An observer connection checks PostgreSQL's lock graph while the winner is paused.
                with engine.connect() as observer:
                    deadline = monotonic() + 5
                    while monotonic() < deadline:
                        blockers = observer.scalar(
                            text("SELECT pg_blocking_pids(:pid)"),
                            {"pid": pids["second"]},
                        )
                        if pids["first"] in blockers:
                            break
                    else:
                        pytest.fail(
                            "PostgreSQL did not report the first refund blocking the second"
                        )
            finally:
                release_first.set()

            winner, rejected = first.result(timeout=15), second.result(timeout=15)
    finally:
        event.remove(engine, "before_cursor_execute", identify_lock_read)
        event.remove(engine, "after_cursor_execute", pause_after_first_write)

    assert winner.status_code == 201
    assert winner.json()["amount_minor"] == 7_000
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "refund_limit_exceeded"
    assert client.get(f"/payments/{captured}").json() == {
        "payment_id": captured,
        "status": "partially_refunded",
        "amount_minor": 10_000,
        "refunded_minor": 7_000,
        "currency": "SGD",
    }
    assert client.get(f"/payments/{captured}/refunds").json() == [winner.json()]
    assert ledger(engine, captured) == (7_000, [("first", 7_000, "SGD")])


@pytest.fixture
def fail_after_first_refund_write(engine):
    writes = []

    def fail_once(conn, cursor, statement, *_):
        if statement.startswith("UPDATE payments") and not writes:
            writes.append(cursor.rowcount)
            raise RuntimeError(
                "Injected failure after PostgreSQL executed the balance update"
            )

    event.listen(engine, "after_cursor_execute", fail_once)
    try:
        yield writes
    finally:
        event.remove(engine, "after_cursor_execute", fail_once)


def test_failed_refund_rolls_back_and_same_key_can_retry(
    client,
    engine,
    captured,
    fail_after_first_refund_write,
):
    failed = refund(client, captured, "retry-demo")
    assert failed.status_code == 500
    assert failed.json()["detail"]["code"] == "internal_error"
    assert fail_after_first_refund_write == [1]
    assert ledger(engine, captured) == (0, [])
    assert client.get(f"/payments/{captured}/refunds").json() == []

    retry = refund(client, captured, "retry-demo")
    assert retry.status_code == 201
    replay = refund(client, captured, "retry-demo")
    assert replay.status_code == 200
    assert replay.json() == retry.json()
    assert client.get(f"/payments/{captured}/refunds").json() == [retry.json()]
    assert ledger(engine, captured) == (7_000, [("retry-demo", 7_000, "SGD")])


def test_capture_event_id_rejects_changed_payload_and_extra_capture(
    client, engine, captured
):
    with engine.connect() as conn:
        event_id = str(
            conn.scalar(
                text("SELECT event_id FROM captures WHERE payment_id = :id"),
                {"id": captured},
            )
        )
    changed = capture(client, captured, event_id, currency="USD")
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "event_payload_conflict"
    extra = capture(client, captured, str(uuid4()))
    assert extra.status_code == 409
    assert extra.json()["detail"]["code"] == "already_captured"
    with engine.connect() as conn:
        assert conn.execute(
            text("""
            SELECT status, currency FROM capture_events WHERE payment_id = :id ORDER BY status
        """),
            {"id": captured},
        ).all() == [("applied", "SGD"), ("rejected", "SGD")]


def test_pending_mismatched_capture_is_rejected_and_valid_capture_can_follow(
    client, engine
):
    payment_id, bad_event = str(uuid4()), str(uuid4())
    assert capture(client, payment_id, bad_event, currency="USD").status_code == 202
    assert create(client, payment_id).json()["status"] == "pending"
    rejected = capture(client, payment_id, bad_event, currency="USD")
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "capture_mismatch"
    assert capture(client, payment_id, str(uuid4())).status_code == 200
    with engine.connect() as conn:
        assert conn.execute(
            text("""
            SELECT status, reason FROM capture_events WHERE event_id = :id
        """),
            {"id": bad_event},
        ).one() == ("rejected", "capture_mismatch")


def test_full_refund_and_key_conflict_preserve_original_amount(
    client, engine, captured
):
    assert refund(client, captured, "same-key", 10_000).status_code == 201
    changed = refund(client, captured, "same-key", 1)
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "idempotency_conflict"
    assert client.get(f"/payments/{captured}").json()["status"] == "refunded"
    assert ledger(engine, captured) == (10_000, [("same-key", 10_000, "SGD")])


def test_invalid_payment_and_refund_requests_leave_database_unchanged(client, engine):
    payment_id, invalid_id = str(uuid4()), str(uuid4())
    assert create(client, invalid_id, 0).status_code == 422
    assert create(client, invalid_id, currency="sgd").status_code == 422
    assert create(client, payment_id).status_code == 201
    assert create(client, payment_id).status_code == 409
    refund_pending = refund(client, payment_id, "pending")
    assert refund_pending.status_code == 409
    assert refund_pending.json()["detail"]["code"] == "payment_not_captured"
    assert refund(client, invalid_id, "missing").status_code == 404
    assert (
        client.post(
            f"/payments/{payment_id}/refunds", json={"amount_minor": 100}
        ).status_code
        == 422
    )
    assert ledger(engine, payment_id) == (0, [])
    with engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT count(*) FROM payments WHERE id = :id"), {"id": invalid_id}
            )
            == 0
        )
