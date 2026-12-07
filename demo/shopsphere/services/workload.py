"""Run read-only ShopSphere demo queries and send metadata to MigrationGuard."""

import argparse
import json
import os
import sys

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from tools.sqlalchemy_adapter import SnapshotResolver, TelemetryAdapter

WORKLOADS = {
    "user": (
        "SELECT u.email, u.display_name FROM public.users AS u WHERE u.id = :id",
        {"id": 1},
    ),
    "order": (
        "SELECT o.order_number, u.email FROM public.orders AS o "
        "JOIN public.users AS u ON u.id = o.user_id WHERE o.order_number = :number",
        {"number": "SS-1001"},
    ),
    "payment": (
        "SELECT p.payment_reference, u.id FROM public.payments AS p "
        "JOIN public.orders AS o ON o.id = p.order_id "
        "JOIN public.users AS u ON u.id = o.user_id WHERE p.payment_reference = :reference",
        {"reference": "PAY-1001"},
    ),
}
MAX_STATE_BYTES = 8 * 1024 * 1024


class DeliveryError(Exception):
    pass


def _run_service(name, state, resolver, client, *, heartbeat):
    credential = state["services"][name]
    engine = create_engine(
        os.environ["SHOPSPHERE_DATABASE_URL"], hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    try:
        adapter = TelemetryAdapter(engine, resolver, credential["version"])
        try:
            row_count = None
            if not heartbeat:
                statement, parameters = WORKLOADS[name]
                with engine.connect() as connection:
                    row_count = len(connection.execute(text(statement), parameters).all())
                if row_count != 1:
                    raise ValueError("Expected a ShopSphere fixture row")

            def send(payload):
                try:
                    response = client.post(
                        "/api/v1/telemetry/query-batches", content=payload,
                        headers={
                            "Authorization": f"Bearer {credential['token']}",
                            "Content-Type": "application/json",
                        },
                    )
                except httpx.TransportError:
                    return False
                if response.status_code >= 500:
                    return False
                if response.status_code != 200:
                    raise DeliveryError(f"HTTP {response.status_code}")
                return True

            if not adapter.flush(send, heartbeat=heartbeat) and not adapter.flush(
                send, heartbeat=heartbeat,
            ):
                raise DeliveryError("temporary telemetry delivery failure")
            print(json.dumps({"service": name, "rows": row_count, "heartbeat_only": heartbeat}))
        finally:
            adapter.close()
    finally:
        engine.dispose()


def main(*, heartbeat=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("all", *WORKLOADS), nargs="?", default="all")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_STATE_BYTES + 1)
        if not raw or len(raw) > MAX_STATE_BYTES:
            raise ValueError("Expected the local bootstrap state on standard input")
        state = json.loads(raw)
        # All demo queries explicitly qualify their tables. No search path proof is needed.
        resolver = SnapshotResolver(state["snapshot"])
        api_url = os.environ["SHOPSPHERE_TELEMETRY_URL"]
        services = WORKLOADS if args.service == "all" else (args.service,)
        with httpx.Client(base_url=api_url, timeout=5, trust_env=False) as client:
            for name in services:
                _run_service(name, state, resolver, client, heartbeat=heartbeat)
    except DeliveryError as error:
        parser.exit(1, f"ShopSphere telemetry failed ({error}).\n")
    except (OSError, ValueError, KeyError, TypeError, SQLAlchemyError) as error:
        parser.exit(1, f"ShopSphere demo failed ({type(error).__name__}).\n")
