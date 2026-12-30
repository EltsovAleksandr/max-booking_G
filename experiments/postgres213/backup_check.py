"""Validate populated upgrade, capture and compare independent pg_restore.

All source rows and the manifest are synthetic and outside Git.
"""

from __future__ import annotations
import argparse
import json
import re
from datetime import datetime, UTC, timedelta
from pathlib import Path
from sqlalchemy import select, insert, update, text
from sqlalchemy.exc import DBAPIError
from backend.booking_core import schema as m
from backend.booking_core.service import BookingCore
from experiments.postgres213.guard import engine, target, MIGRATOR, APP
from experiments.postgres213.inspection import (
    catalog,
    acl_snapshot,
    data_snapshot,
    sequence_snapshot,
    CORE_TABLES,
)
from experiments.postgres213.baseline import NOW, START
from experiments.postgres213.operations import VariantCore
from experiments.postgres213.test_live import SECURITY_TABLES, digest

TABLES = CORE_TABLES + SECURITY_TABLES + ("alembic_version_213",)


def serial(x):
    return json.loads(json.dumps(x, default=str, sort_keys=True, ensure_ascii=False))


def snapshot():
    t, _ = target(MIGRATOR)
    e = engine(MIGRATOR)
    try:
        with e.connect() as c:
            return serial(
                {
                    "catalog": catalog(c, t.schema),
                    "acl": acl_snapshot(c, t.schema),
                    "data": data_snapshot(c, t.schema, TABLES),
                    "sequences": sequence_snapshot(c, t.schema),
                }
            )
    finally:
        e.dispose()


def normalized_early(data):
    return {
        k: sorted(
            json.dumps(
                {a: b for a, b in json.loads(v).items() if a != "verified_at"},
                sort_keys=True,
            )
            for v in rows
        )
        for k, rows in data.items()
    }


def verify_core_delta(baseline, head):
    # Independent contract for known intentional differences. Compare every
    # original column, constraint and index from actual early PG catalog.
    before = {tuple(r[:3]): list(r) for r in baseline["columns"]}
    after = {tuple(r[:3]): list(r) for r in head["columns"]}
    nullable = {
        ("bookings", "client_profile_id"),
        ("booking_history", "actor_profile_id"),
        ("audit_actions", "actor_profile_id"),
    }
    for key, col in before.items():
        candidate = col.copy()
        if (col[0], col[2]) in nullable:
            assert candidate[4] is True
            candidate[4] = False
        assert after.pop(key) == candidate, key
    assert [(r[0], r[2], r[4]) for r in after.values()] == [
        ("channel_links", "verified_at", False)
    ]
    old_constraints = {(r[0], r[1]): list(r) for r in baseline["constraints"]}
    new_constraints = {(r[0], r[1]): list(r) for r in head["constraints"]}
    removed = ("bookings", "fk_bookings_organization_id_client_cards")
    assert removed in old_constraints and removed not in new_constraints
    del old_constraints[removed]
    for key, value in old_constraints.items():
        assert new_constraints.pop(key) == value, key
    assert set(new_constraints) == {
        ("bookings", "fk_bookings_card_tenant"),
        ("channel_links", "channel_links_verified_at_check"),
        ("channel_links", "uq_channel_profile_link"),
        ("organization_owners", "owner_primary_commit"),
        ("organizations", "organization_primary_commit"),
    }, set(new_constraints)
    old_indexes = {(r[0], r[1]): list(r) for r in baseline["indexes"]}
    new_indexes = {(r[0], r[1]): list(r) for r in head["indexes"]}
    for key, value in old_indexes.items():
        assert new_indexes.pop(key) == value, key
    assert set(new_indexes) == {
        ("bookings", "ix_bookings_card_tenant"),
        ("channel_links", "uq_channel_profile_link"),
    }
    print(
        "HEAD CORE DELTA: all original columns/constraints/indexes preserved except explicitly documented FK/nullability; only expected additions",
        flush=True,
    )


def prepare(early, manifest):
    saved = json.loads(early.read_text())
    i = saved["ids"]
    t, _ = target(MIGRATOR)
    mig = engine(MIGRATOR)
    app = engine(APP)
    core = VariantCore(app)
    s = f'"{t.schema}"'
    try:
        with mig.connect() as c:
            now = data_snapshot(c, t.schema)
            verify_core_delta(saved["catalog"], catalog(c, t.schema, CORE_TABLES))
        assert normalized_early(now) == normalized_early(saved["data"]), (
            "Early rows changed during upgrade/restart"
        )
        b = core.my_bookings(i["client"])[0]
        assert (b["id"], b["version"], b["service_price_kopecks"]) == (
            i["bid"],
            2,
            250000,
        )
        assert len(core.booking_history(i["client"], i["org"], i["bid"])) == 2
        assert (
            core.staff_access(i["owner"], i["org"], i["staff"])["member_id"]
            == i["member"]
        )
        print(
            "UPGRADE/RESTART: 20/20 source tables preserved (verified_at new NULL), v2, amount, member, history",
            flush=True,
        )
        quote = core.offer_for(i["client"], i["org"], i["staff"], i["svc"])["token"]
        second = core.create_booking(
            i["client"],
            i["org"],
            i["staff"],
            i["svc"],
            START + timedelta(hours=3),
            "Synthetic second",
            None,
            "head-create",
            NOW,
            offer_token=quote,
        )
        canceled = core.cancel(i["client"], i["org"], i["bid"], 2, "head-cancel", NOW)
        assert canceled["version"] == 3
        card = core.create_guest_card(i["owner"], i["org"], "Guest on head", NOW)
        guest = core.create_guest_booking(
            i["owner"],
            i["org"],
            i["staff"],
            i["svc"],
            card,
            START + timedelta(hours=5),
            "head-guest",
            NOW,
            offer_token=core.offer_for(i["owner"], i["org"], i["staff"], i["svc"])[
                "token"
            ],
        )
        real_now = datetime.now(UTC) - timedelta(seconds=30)
        with mig.begin() as c:
            link = c.execute(
                select(m.channels.c.id).where(m.channels.c.profile_id == i["client"])
            ).scalar_one()
            c.execute(
                text(f"UPDATE {s}.channel_links SET verified_at=:t WHERE id=:id"),
                {"t": real_now, "id": link},
            )
            c.execute(
                text(f"""INSERT INTO {s}.profile_sessions(profile_id,link_id,token_digest,issued_at,expires_at)
              VALUES(:p,:l,:dg,:i,:ex)"""),
                {
                    "p": i["client"],
                    "l": link,
                    "dg": digest("backup-synthetic-session"),
                    "i": real_now + timedelta(seconds=1),
                    "ex": real_now + timedelta(hours=1),
                },
            )
            c.execute(
                text(
                    f"INSERT INTO {s}.security_factors(profile_id,kind,created_at) VALUES(:p,'totp',:t)"
                ),
                {"p": i["client"], "t": real_now},
            )
            sid = c.execute(
                text(
                    f"INSERT INTO {s}.recovery_code_sets(profile_id,issued_at) VALUES(:p,:t) RETURNING id"
                ),
                {"p": i["client"], "t": real_now},
            ).scalar_one()
            c.execute(
                text(
                    f"INSERT INTO {s}.recovery_codes(set_id,ordinal,code_digest) VALUES(:s,:o,:dg)"
                ),
                [
                    dict(s=sid, o=n, dg=digest(f"backup-synthetic-code-{n}"))
                    for n in range(1, 11)
                ],
            )
            c.execute(
                text(
                    f"INSERT INTO {s}.calendar_subscription_handles(profile_id,token_digest,issued_at) VALUES(:p,:dg,:t)"
                ),
                {"p": i["client"], "dg": digest("backup-handle"), "t": real_now},
            )
        ids = {**i, "confirmed": second["id"], "guest": guest["id"]}
        manifest.write_text(
            json.dumps(
                {"ids": ids, "snapshot": snapshot()}, ensure_ascii=False, sort_keys=True
            )
        )
        manifest.chmod(0o600)
        print(
            "SOURCE populated: cancelled v3 + history; confirmed + guest, security boundary synthetic rows",
            flush=True,
        )
    finally:
        mig.dispose()
        app.dispose()


def verify(manifest):
    saved = json.loads(manifest.read_text())
    i = saved["ids"]
    actual = snapshot()
    expected = saved["snapshot"]
    # PG17 pg_dump rewrites exactly these varchar-array casts when parsing
    # CHECKs on restore. Do not ignore arbitrary catalog differences.
    allowed = {
        "ck_bookings_status",
        "ck_positions_schedule_scope",
        "ck_schedule_exceptions_kind_bounds",
    }
    differences = []
    for old, new in zip(
        expected["catalog"]["constraints"],
        actual["catalog"]["constraints"],
        strict=True,
    ):
        if old != new:
            assert old[:6] == new[:6] and old[1] in allowed, (old[:3], new[:3])
            rewritten = re.sub(
                r"\(ARRAY\[([^\]]+)\]::text\[\]\)",
                lambda m: (
                    "(ARRAY["
                    + m.group(1).replace(
                        "::character varying", "::character varying::text"
                    )
                    + "])"
                ),
                old[-1],
            )
            assert rewritten == new[-1], old[1]
            differences.append(old[1])
            old[-1] = rewritten
    assert actual == expected, [k for k in actual if actual[k] != expected[k]]
    print("PG dump-equivalent CHECK cast rewrites:", differences, flush=True)
    print(
        "RESTORE/RESTART comparison: equivalent catalog, identical",
        len(actual["data"]),
        "tables incl. version,",
        sum(len(r) for r in actual["data"].values()),
        "rows;",
        len(actual["catalog"]["constraints"]),
        "constraints;",
        len(actual["catalog"]["indexes"]),
        "indexes;",
        len(actual["catalog"]["triggers"]),
        "triggers;",
        len(actual["catalog"]["functions"]),
        "functions; ACL + identities/sequences identical",
        flush=True,
    )
    mig = engine(MIGRATOR)
    app = engine(APP)
    core = BookingCore(app)
    t, _ = target(APP)
    try:
        bookings = {b["id"]: b for b in core.my_bookings(i["client"])}
        assert (
            bookings[i["bid"]]["status"] == "cancelled"
            and bookings[i["bid"]]["version"] == 3
        )
        assert bookings[i["confirmed"]]["service_price_kopecks"] == 250000
        assert [
            x["kind"] for x in core.booking_history(i["client"], i["org"], i["bid"])
        ] == ["created", "rescheduled", "cancelled"]
        assert (
            core.staff_access(i["owner"], i["org"], i["staff"])["member_id"]
            == i["member"]
        )
        with mig.connect() as c:
            b = dict(
                c.execute(select(m.bookings).where(m.bookings.c.id == i["confirmed"]))
                .mappings()
                .one()
            )
            b.pop("id")
        try:
            with app.begin() as c:
                c.execute(insert(m.bookings).values(**b))
        except DBAPIError as ex:
            assert ex.orig.sqlstate == "23P01"
        else:
            raise AssertionError("Restored overlap accepted")
        # Note: failed INSERT advances identity sequences by design. Snapshot
        # comparison above precedes the negative write; no row was committed.
        try:
            with app.begin() as c:
                c.exec_driver_sql(f'CREATE TABLE "{t.schema}".forbidden(id int)')
        except DBAPIError as ex:
            assert ex.orig.sqlstate == "42501"
        else:
            raise AssertionError("Restored app has DDL")
        for bad in (
            lambda c: c.execute(
                update(m.bookings)
                .where(m.bookings.c.id == i["confirmed"])
                .values(status="bogus")
            ),
            lambda c: c.execute(
                update(m.positions)
                .where(m.positions.c.organization_id == i["org"])
                .values(schedule_scope="bogus")
            ),
            lambda c: c.execute(
                insert(m.exceptions).values(
                    organization_id=i["org"],
                    staff_id=i["staff"],
                    local_date=datetime(2027, 1, 7).date(),
                    kind="bogus",
                    start_minute=1,
                    end_minute=2,
                )
            ),
        ):
            try:
                with app.begin() as c:
                    bad(c)
            except DBAPIError as ex:
                assert ex.orig.sqlstate == "23514"
            else:
                raise AssertionError("Restored CHECK accepted invalid value")
        print(
            "Restored existing core read: cancelled v3, 3 history rows, confirmed amount, exact membership; EXCLUDE 23P01, DDL 42501, 3 CHECK 23514",
            flush=True,
        )
    finally:
        mig.dispose()
        app.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("prepare", "verify"))
    p.add_argument("--early", type=Path)
    p.add_argument("--manifest", type=Path, required=True)
    a = p.parse_args()
    if a.action == "prepare":
        if not a.early:
            p.error("--early required")
        prepare(a.early, a.manifest)
    else:
        verify(a.manifest)
