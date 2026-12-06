import argparse
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import httpx


def run(base_url):
    payment_id, event_id = str(uuid4()), str(uuid4())
    payment_path = f"/payments/{payment_id}"
    refund_path = f"{payment_path}/refunds"
    payment = {"payment_id": payment_id, "amount_minor": 10_000, "currency": "SGD"}
    start = Barrier(2)

    def refund(key):
        with httpx.Client(base_url=base_url, timeout=15) as client:
            start.wait(timeout=10)
            return client.post(
                refund_path,
                json={"amount_minor": 7_000},
                headers={"Idempotency-Key": key},
            )

    with httpx.Client(base_url=base_url, timeout=15) as client:
        client.post("/payments", json=payment).raise_for_status()
        client.post(
            "/webhooks/captures", json={**payment, "event_id": event_id}
        ).raise_for_status()
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = dict(
                zip(
                    ("refund-a", "refund-b"),
                    workers.map(refund, ("refund-a", "refund-b")),
                )
            )

        stored_payment = client.get(payment_path).raise_for_status().json()
        stored_refunds = client.get(refund_path).raise_for_status().json()

    print(f"Payment {payment_id} captured SGD 100.00")
    for key, response in results.items():
        if response.status_code == 201:
            print(f"{key}: HTTP 201, refund {response.json()['refund_id']}")
        else:
            print(f"{key}: HTTP {response.status_code}, {response.text}")

    if sorted(result.status_code for result in results.values()) != [201, 409]:
        raise RuntimeError("Expected one refund to succeed and one to be rejected")
    accepted = next(
        response.json() for response in results.values() if response.status_code == 201
    )
    rejected = next(
        response.json() for response in results.values() if response.status_code == 409
    )
    if rejected["detail"]["code"] != "refund_limit_exceeded":
        raise RuntimeError("Refund was rejected for the wrong reason")
    if (
        stored_payment["refunded_minor"] != 7_000
        or stored_payment["status"] != "partially_refunded"
        or stored_refunds != [accepted]
        or accepted["amount_minor"] != 7_000
        or accepted["currency"] != "SGD"
    ):
        raise RuntimeError(
            f"Unexpected payment and refund history: {stored_payment}, {stored_refunds}"
        )
    print("Refund history: 1 row, SGD 70.00 refunded, SGD 30.00 remaining.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Race two SGD 70.00 refunds over HTTP")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    run(parser.parse_args().base_url)
