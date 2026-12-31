"""Opt-in live regression checks for the two lab safety findings in CHANGE-059.

Use a new empty head for each invocation. Only the disposable mode inserts
synthetic rows and attempts a downgrade. Never touch the backup source.
"""

import argparse
import os
import subprocess
import sys
from datetime import timedelta

from sqlalchemy import text

from experiments.postgres213.backup_check import snapshot
from experiments.postgres213.baseline import NOW, START, fixture
from experiments.postgres213.guard import (
    MIGRATOR,
    GuardError,
    check_fixture_start,
    engine,
    target,
    verify_cursor,
)
from experiments.postgres213.migrated_core_checks import existing_schema, reconnect
from experiments.postgres213.operations import VariantCore


def refused(operation, message):
    try:
        operation()
    except GuardError as exc:
        if message not in str(exc):
            raise
        return
    raise AssertionError(f"Expected refusal: {message}")


def run(*, disposable):
    if os.getenv("TP213_LIVE") != "1":
        raise ValueError("Requires TP213_LIVE=1")
    if disposable and os.getenv("TP213_DISPOSABLE") != "1":
        raise ValueError("Requires TP213_DISPOSABLE=1")
    t, _ = target(MIGRATOR)
    mg = engine(MIGRATOR, disposable=disposable)
    try:
        with mg.connect() as conn, conn.connection.driver_connection.cursor() as cur:
            if verify_cursor(cur, t) is not disposable:
                raise GuardError("Selected mode does not match registered run")

        if not disposable:

            def connect_again():
                app = reconnect(t.schema)
                try:
                    with app.connect():
                        pass
                finally:
                    app.dispose()

            refused(existing_schema, "registered disposable")
            refused(connect_again, "registered disposable")
            print("PASS protected fixture start and reconnect refused")
            return

        check_fixture_start()
        with mg.begin() as writer:
            writer.exec_driver_sql(
                f'LOCK TABLE "{t.schema}".bookings IN ROW EXCLUSIVE MODE'
            )
            refused(check_fixture_start, "busy")
        print("PASS fixture refused while writer holds lock")

        app, schema = existing_schema()
        try:
            ids = fixture(app)
            core = VariantCore(app)
            owner, org, staff, service = (
                ids[k] for k in ("owner", "org", "staff", "svc")
            )
            card = core.create_guest_card(owner, org, "Synthetic guest", NOW)
            quote = core.offer_for(owner, org, staff, service)
            core.create_guest_booking(
                owner,
                org,
                staff,
                service,
                card,
                START + timedelta(hours=3),
                "audit-guest",
                NOW,
                offer_token=quote["token"],
            )
            with mg.begin() as conn:
                conn.execute(
                    text(
                        f'INSERT INTO "{schema}".login_events(profile_id, occurred_at, kind) VALUES (:p,:now,:kind)'
                    ),
                    {"p": owner, "now": NOW, "kind": "synthetic"},
                )
        finally:
            app.dispose()

        before = snapshot()
        refused(existing_schema, "contains data")
        again = reconnect(t.schema)
        try:
            if len(VariantCore(again).my_bookings(ids["client"])) != 1:
                raise AssertionError("Existing group could not reconnect")
        finally:
            again.dispose()
        print("PASS second suite refused, reconnect inside current suite allowed")

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                "experiments/postgres213/alembic.ini",
                "downgrade",
                "p213_02",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if (
            result.returncode == 0
            or "GuardError: Experimental schema contains data" not in result.stderr
        ):
            raise AssertionError("Populated downgrade did not stop at preflight")
        if snapshot() != before:
            raise AssertionError(
                "Blocked downgrade changed schema, rows, ACL or sequences"
            )
        print("PASS populated downgrade refused at head with identical snapshot")
    finally:
        mg.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("protected", "disposable"), required=True)
    args = parser.parse_args()
    run(disposable=args.mode == "disposable")
