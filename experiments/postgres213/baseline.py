"""Baseline defects and early populated revision; never touches a real profile."""

from __future__ import annotations
import argparse
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from sqlalchemy import select, insert, update, delete
from sqlalchemy.exc import IntegrityError
from backend.booking_core import schema as m
from backend.booking_core.audit_database import create_test_schema
from backend.booking_core.service import BookingCore, ident
from experiments.postgres213.guard import engine, target, APP, MIGRATOR
from experiments.postgres213.inspection import catalog, data_snapshot, CORE_TABLES

NOW = datetime(2027, 1, 1, tzinfo=UTC)
START = datetime(2027, 1, 2, 6, tzinfo=UTC)
DAY = date(2027, 1, 2)


def fixture(eng):
    core = BookingCore(eng)
    with eng.begin() as c:
        owner, client, master, other = [
            ident(c, m.profiles, display_name=x)
            for x in ("Owner", "Client", "Master", "Other")
        ]
        ident(
            c,
            m.channels,
            profile_id=client,
            channel="max",
            external_user_id=f"synthetic-client-{client}",
        )
    org = core.create_organization(
        owner, "Synthetic organization", "Europe/Moscow", NOW
    )
    staff = core.create_staff(owner, org, "Synthetic staff", NOW, master)
    svc = core.create_service(owner, org, "Synthetic service", 60, 250000, NOW)
    core.assign(owner, org, staff, svc, NOW)
    member = core.grant_own_schedule(owner, org, staff, NOW)
    core.set_weekly(owner, org, staff, [(6, 540, 1080)], NOW)
    quote = core.offer_for(client, org, staff, svc)["token"]
    b = core.create_booking(
        client,
        org,
        staff,
        svc,
        START,
        "Synthetic client",
        None,
        "early",
        NOW,
        offer_token=quote,
    )
    b = core.reschedule(
        client, org, b["id"], 1, START + timedelta(hours=1), "early-move", NOW
    )
    return dict(
        owner=owner,
        client=client,
        master=master,
        other=other,
        org=org,
        staff=staff,
        svc=svc,
        member=member,
        bid=b["id"],
    )


def rejects(eng, fn, code):
    try:
        with eng.begin() as c:
            fn(c)
    except IntegrityError as e:
        assert e.orig.sqlstate == code, (e.orig.sqlstate, code)
    else:
        raise AssertionError("Expected constraint failure " + code)


def run(output):
    t, _ = target(MIGRATOR)
    mig = engine(MIGRATOR)
    app = engine(APP)
    demo, demo_schema = create_test_schema()
    try:
        with mig.connect() as c, demo.connect() as ref:
            c.exec_driver_sql("SET LOCAL search_path=pg_catalog,public")
            ref.exec_driver_sql("SET LOCAL search_path=pg_catalog,public")
            a = catalog(c, t.schema, CORE_TABLES)
            b = catalog(ref, demo_schema, CORE_TABLES)
            assert a == b, [(k, len(a[k]), len(b[k])) for k in a if a[k] != b[k]]
            print(
                "FROZEN_BASELINE_MATCH",
                len(CORE_TABLES),
                {k: len(v) for k, v in a.items()},
                flush=True,
            )
        ids = fixture(app)
        with mig.begin() as c:
            card = ident(c, m.cards, organization_id=ids["org"], display_name="Guest")
            old = dict(
                c.execute(select(m.bookings).where(m.bookings.c.id == ids["bid"]))
                .mappings()
                .one()
            )
        guest = {k: v for k, v in old.items() if k != "id"}
        guest.update(
            client_card_id=card,
            client_profile_id=None,
            client_name="Guest",
            starts_at=START + timedelta(hours=3),
            ends_at=START + timedelta(hours=4),
        )
        rejects(mig, lambda c: c.execute(insert(m.bookings).values(**guest)), "23502")
        rejects(
            mig,
            lambda c: c.execute(
                delete(m.profiles).where(m.profiles.c.id == ids["client"])
            ),
            "23503",
        )
        with mig.begin() as c:
            c.execute(
                update(m.owners)
                .where(m.owners.c.organization_id == ids["org"])
                .values(is_primary=False)
            )
        with mig.connect() as c:
            count = c.execute(
                select(m.owners).where(
                    m.owners.c.organization_id == ids["org"],
                    m.owners.c.is_primary,
                    m.owners.c.is_active,
                )
            ).all()
            assert not count
        with mig.begin() as c:
            c.execute(
                update(m.owners)
                .where(m.owners.c.organization_id == ids["org"])
                .values(is_primary=True)
            )
        print(
            "BASELINE guest client_profile NULL=23502; profile DELETE=23503; zero primary accepted",
            flush=True,
        )
        with mig.connect() as c:
            snapshot = data_snapshot(c, t.schema)
        output.write_text(
            json.dumps(
                {"ids": ids, "data": snapshot, "catalog": a},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        print(
            "EARLY revision populated and captured: booking v2, owner/staff access and price 250000",
            flush=True,
        )
    finally:
        mig.dispose()
        app.dispose()
        demo.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, required=True)
    run(p.parse_args().output)
