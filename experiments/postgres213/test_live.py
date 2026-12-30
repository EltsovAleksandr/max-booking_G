"""Actual PostgreSQL 17.12 integration checks for the migrated variant.

Run ONLY on a registered disposable head namespace, never the demo schema.
"""

from __future__ import annotations

import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, UTC, timedelta
from unittest.mock import patch
import psycopg
from sqlalchemy import select, insert, update, text
from sqlalchemy.exc import DBAPIError

from backend.booking_core import schema as m
from backend.pg_config import PgConfigError
from backend.booking_core.service import CoreError, ident
from experiments.postgres213.guard import (
    engine,
    target,
    verify_cursor,
    GuardError,
    APP,
    MIGRATOR,
)
from experiments.postgres213.baseline import fixture, NOW, START, DAY
from experiments.postgres213.inspection import catalog, data_snapshot, CORE_TABLES
from experiments.postgres213.operations import VariantCore, delete_profile_variant

SECURITY_TABLES = (
    "profile_sessions",
    "login_requests",
    "security_factors",
    "recovery_code_sets",
    "recovery_codes",
    "login_events",
    "calendar_subscription_handles",
)
ALL_TABLES = CORE_TABLES + SECURITY_TABLES


def digest(label):
    return hashlib.sha256(label.encode()).digest()


class GuardConfigTests(unittest.TestCase):
    def test_bad_config_before_connect(self):
        env = {
            "TP213_ENABLE": "1",
            "BOOKING_PG_TARGET": "test",
            "TP213_INSTANCE": "a" * 32,
            "TP213_RUN": "b" * 32,
            "TP213_HOST": "127.0.0.1",
            "TP213_PORT": "5432",
            "TP213_MIGRATOR_PASSWORD": "synthetic-only",
            "BOOKING_PG_DB_TEST": "booking_test",
        }
        for update_values in [
            {"TP213_ENABLE": "0"},
            {"BOOKING_PG_TARGET": "dev"},
            {"TP213_RUN": "public"},
            {"TP213_INSTANCE": "x"},
            {"TP213_HOST": "192.0.2.1"},
            {"BOOKING_PG_DB_TEST": "booking_dev"},
            {"TP213_MIGRATOR_PASSWORD": ""},
            {"TP213_PORT": "0"},
        ]:
            with (
                self.subTest(update=tuple(update_values)),
                self.assertRaises((GuardError, PgConfigError)),
            ):
                target(MIGRATOR, {**env, **update_values})
        t, url = target(MIGRATOR, env)
        self.assertEqual(t.schema, "tp213_" + "b" * 32)
        self.assertNotIn("synthetic-only", str(url))


@unittest.skipUnless(
    os.getenv("TP213_LIVE") == "1", "Explicit TP213 live test required"
)
class MigratedVariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t, _ = target(MIGRATOR)
        cls.mig = engine(MIGRATOR, disposable=True)
        cls.app = engine(APP, disposable=True)
        cls.core = VariantCore(cls.app)
        cls.s = f'"{cls.t.schema}"'
        with cls.mig.connect() as c:
            assert (
                c.exec_driver_sql(
                    f"select version_num from {cls.s}.alembic_version_213"
                ).scalar_one()
                == "p213_07"
            )

    @classmethod
    def tearDownClass(cls):
        cls.mig.dispose()
        cls.app.dispose()

    def setUp(self):
        self.ids = fixture(self.app)

    def e(self, statement, params=None, *, conn=None):
        if conn is not None:
            return conn.execute(
                text(statement.replace("S.", self.s + ".")), params or {}
            )
        with self.mig.begin() as c:
            result = c.execute(
                text(statement.replace("S.", self.s + ".")), params or {}
            )
            return result.fetchall() if result.returns_rows else result.rowcount

    def expect_pg(self, eng, fn, code):
        with self.assertRaises(DBAPIError) as error:
            with eng.begin() as c:
                fn(c)
        self.assertEqual(error.exception.orig.sqlstate, code)

    def expect_core(self, fn, code):
        with self.assertRaises(CoreError) as err:
            fn()
        self.assertEqual(err.exception.code, code)

    def test_real_guard_rejects_wrong_instance_run_and_database(self):
        for changed in ({"TP213_INSTANCE": "0" * 32}, {"TP213_RUN": "0" * 32}):
            eng = engine(MIGRATOR, {**os.environ, **changed})
            try:
                with self.assertRaises(GuardError):
                    with eng.connect():
                        pass
            finally:
                eng.dispose()
        with psycopg.connect(
            host=os.environ["BOOKING_PG_HOST"],
            port=os.environ["BOOKING_PG_PORT"],
            dbname="booking_dev",
            user=os.environ["BOOKING_PG_USER"],
            password=os.environ["PG_MIGRATOR_PASSWORD"],
        ) as c:
            with self.assertRaises(GuardError), c.cursor() as cur:
                verify_cursor(cur, self.t)

    def test_roles_no_ddl_no_auth_secret_reads(self):
        s = self.s
        for sql in (
            f"CREATE TABLE {s}.forbidden(id int)",
            "CREATE TABLE public.forbidden(id int)",
            "CREATE TEMP TABLE forbidden(id int)",
            f"ALTER TABLE {s}.bookings ADD forbidden int",
            f"DROP TABLE {s}.bookings",
            "CREATE SCHEMA forbidden",
            "SET ROLE tp213_migrator",
            f"SELECT * FROM {s}.profile_sessions",
            f"SELECT * FROM {s}.alembic_version_213",
            f"UPDATE {s}.audit_actions SET action='forbidden'",
            f"DELETE FROM {s}.booking_history",
        ):
            self.expect_pg(self.app, lambda c, sql=sql: c.exec_driver_sql(sql), "42501")
        with self.app.connect() as c:
            self.assertEqual(
                c.exec_driver_sql("select current_database(),current_user").one(),
                ("booking_test", APP),
            )
            self.assertEqual(self.core.my_bookings(self.ids["client"])[0]["version"], 2)
        with self.mig.begin() as c:
            c.exec_driver_sql(f"CREATE TABLE {s}.ddl_probe(id int)")
            c.exec_driver_sql(f"DROP TABLE {s}.ddl_probe")
        self.expect_pg(
            self.mig, lambda c: c.exec_driver_sql("CREATE SCHEMA forbidden"), "42501"
        )
        self.expect_pg(
            self.mig, lambda c: c.exec_driver_sql("DROP EXTENSION btree_gist"), "42501"
        )
        self.assertEqual(
            self.e("select extname from pg_extension where extname='btree_gist'"),
            [("btree_gist",)],
        )

    def test_head_catalog_expected(self):
        with self.mig.connect() as c:
            names = set(
                c.execute(
                    text("select tablename from pg_tables where schemaname=:s"),
                    {"s": self.t.schema},
                ).scalars()
            )
            self.assertEqual(names, set(ALL_TABLES) | {"alembic_version_213"})
            structure = catalog(c, self.t.schema)
        constraints = {(x[0], x[1]): x for x in structure["constraints"]}
        self.assertIn(
            "FOREIGN KEY (organization_id, client_card_id)",
            constraints["bookings", "fk_bookings_card_tenant"][-1],
        )
        self.assertNotIn(
            ("bookings", "fk_bookings_organization_id_client_cards"), constraints
        )
        self.assertEqual(constraints["bookings", "bookings_no_staff_overlap"][2], "x")
        self.assertEqual(
            constraints["staff_schedule", "staff_schedule_no_overlap"][2], "x"
        )
        self.assertTrue(
            any(
                "WHERE" in i[-1] and i[1] == "uq_organization_primary_owner"
                for i in structure["indexes"]
            )
        )
        self.assertTrue(
            any(
                "WHERE" in i[-1] and i[1] == "uq_recovery_active_set"
                for i in structure["indexes"]
            )
        )
        for table, column in [
            ("bookings", "client_profile_id"),
            ("booking_history", "actor_profile_id"),
            ("audit_actions", "actor_profile_id"),
        ]:
            self.assertFalse(
                next(
                    r for r in structure["columns"] if r[0] == table and r[2] == column
                )[4]
            )
        self.assertTrue(all(x[5] for x in constraints.values()))
        self.assertTrue(all(x[3] for x in structure["indexes"]))

    def test_app_cannot_unlink_registered_visit(self):
        i = self.ids
        self.expect_pg(
            self.app,
            lambda c: c.execute(
                update(m.bookings)
                .where(m.bookings.c.id == i["bid"])
                .values(client_profile_id=None)
            ),
            "23514",
        )
        self.assertEqual(
            self.e(
                "select client_profile_id from S.bookings where id=:b", {"b": i["bid"]}
            ),
            [(i["client"],)],
        )

    def test_guest_card_booking_move_cancel_and_no_intents(self):
        i = self.ids
        card = self.core.create_guest_card(i["owner"], i["org"], "Guest", NOW)
        offer = self.core.offer_for(i["owner"], i["org"], i["staff"], i["svc"])["token"]
        start = START + timedelta(hours=3)
        b = self.core.create_guest_booking(
            i["owner"],
            i["org"],
            i["staff"],
            i["svc"],
            card,
            start,
            "guest",
            NOW,
            offer_token=offer,
        )
        repeat = self.core.create_guest_booking(
            i["owner"],
            i["org"],
            i["staff"],
            i["svc"],
            card,
            start,
            "guest",
            NOW,
            offer_token=offer,
        )
        self.assertEqual(repeat["id"], b["id"])
        self.assertTrue(repeat["replayed"])
        self.assertEqual(
            self.e(
                "select profile_id,phone,display_name from S.client_cards where id=:id",
                {"id": card},
            ),
            [(None, None, "Guest")],
        )
        self.assertEqual(
            self.e(
                "select client_profile_id,service_price_kopecks from S.bookings where id=:b",
                {"b": b["id"]},
            ),
            [(None, 250000)],
        )
        self.core.reschedule(
            i["owner"],
            i["org"],
            b["id"],
            1,
            start + timedelta(hours=1),
            "guest-move",
            NOW,
        )
        self.core.cancel(i["owner"], i["org"], b["id"], 2, "guest-cancel", NOW)
        self.assertEqual(
            [
                x["kind"]
                for x in self.core.booking_history(i["owner"], i["org"], b["id"])
            ],
            ["created", "rescheduled", "cancelled"],
        )
        self.assertEqual(
            self.e(
                "select count(*) from S.notification_intents where booking_id=:b",
                {"b": b["id"]},
            ),
            [(0,)],
        )
        self.expect_core(
            lambda: self.core.booking_history(i["client"], i["org"], b["id"]),
            "not_found",
        )

    def test_foreign_guest_card_even_null_rejected(self):
        i = self.ids
        other = self.core.create_organization(i["owner"], "Other", "UTC", NOW)
        foreign = self.core.create_guest_card(i["owner"], other, "Foreign guest", NOW)
        offer = self.core.offer_for(i["owner"], i["org"], i["staff"], i["svc"])["token"]
        self.expect_core(
            lambda: self.core.create_guest_booking(
                i["owner"],
                i["org"],
                i["staff"],
                i["svc"],
                foreign,
                START + timedelta(hours=3),
                "bad",
                NOW,
                offer_token=offer,
            ),
            "guest_card_required",
        )
        with self.mig.connect() as c:
            b = dict(
                c.execute(select(m.bookings).where(m.bookings.c.id == i["bid"]))
                .mappings()
                .one()
            )
            b.pop("id")
        b.update(
            client_profile_id=None,
            client_card_id=foreign,
            starts_at=START + timedelta(hours=3),
            ends_at=START + timedelta(hours=4),
        )
        self.expect_pg(
            self.mig, lambda c: c.execute(insert(m.bookings).values(**b)), "23503"
        )

    def test_link_by_phone_cannot_adopt_existing_visit(self):
        i = self.ids
        card = self.core.create_guest_card(i["owner"], i["org"], "Old guest", NOW)
        self.e(
            "update S.client_cards set phone='synthetic-same-contact' where id=:c",
            {"c": card},
        )
        offer = self.core.offer_for(i["owner"], i["org"], i["staff"], i["svc"])["token"]
        b = self.core.create_guest_booking(
            i["owner"],
            i["org"],
            i["staff"],
            i["svc"],
            card,
            START + timedelta(hours=3),
            "guest",
            NOW,
            offer_token=offer,
        )
        # New registered client submits same contact. No phone matching/merge.
        q = self.core.offer_for(i["other"], i["org"], i["staff"], i["svc"])["token"]
        new = self.core.create_booking(
            i["other"],
            i["org"],
            i["staff"],
            i["svc"],
            START + timedelta(hours=4),
            "New person",
            "synthetic-same-contact",
            "new",
            NOW,
            offer_token=q,
        )
        self.assertEqual(
            [x["id"] for x in self.core.my_bookings(i["other"])], [new["id"]]
        )
        self.assertEqual(
            self.e(
                "select count(*) from S.client_cards where organization_id=:o and phone='synthetic-same-contact'",
                {"o": i["org"]},
            ),
            [(2,)],
        )
        # Explicit synthetic link (not a public adapter), another profile gets
        # only future bookings; a historical null participant cannot be adopted.
        with self.mig.begin() as c:
            new_profile = ident(c, m.profiles, display_name="Verified new profile")
        self.e(
            "update S.client_cards set profile_id=:p where id=:c",
            {"p": new_profile, "c": card},
        )
        self.assertEqual(self.core.my_bookings(new_profile), [])
        self.expect_pg(
            self.mig,
            lambda c: c.execute(
                update(m.bookings)
                .where(m.bookings.c.id == b["id"])
                .values(client_profile_id=new_profile)
            ),
            "23514",
        )
        self.expect_core(
            lambda: self.core.booking_history(new_profile, i["org"], b["id"]),
            "not_found",
        )

    def test_zero_and_two_primary_refused_on_commit(self):
        i = self.ids
        self.expect_pg(
            self.app,
            lambda c: c.execute(
                update(m.owners)
                .where(m.owners.c.organization_id == i["org"])
                .values(is_primary=False)
            ),
            "23514",
        )
        self.expect_pg(
            self.app,
            lambda c: c.execute(
                insert(m.owners).values(
                    organization_id=i["org"], profile_id=i["other"], is_primary=True
                )
            ),
            "23505",
        )
        self.expect_pg(
            self.app,
            lambda c: ident(c, m.organizations, name="No primary", timezone="UTC"),
            "23514",
        )
        self.assertEqual(
            self.e(
                "select profile_id from S.organization_owners where organization_id=:o and is_primary and is_active",
                {"o": i["org"]},
            ),
            [(i["owner"],)],
        )

    def test_transfer_one_transaction_and_audit(self):
        i = self.ids
        with self.app.begin() as c:
            c.execute(
                insert(m.owners).values(
                    organization_id=i["org"], profile_id=i["client"], is_primary=False
                )
            )
        self.core.transfer_primary(i["owner"], i["org"], i["owner"], i["other"], NOW)
        self.assertEqual(
            self.e(
                "select profile_id,is_primary,is_active from S.organization_owners where organization_id=:o order by profile_id",
                {"o": i["org"]},
            ),
            [
                (i["owner"], False, False),
                (i["client"], False, True),
                (i["other"], True, True),
            ],
        )
        self.expect_core(
            lambda: self.core.staff_access(i["owner"], i["org"], i["staff"]),
            "forbidden",
        )
        self.assertTrue(
            self.core.staff_access(i["other"], i["org"], i["staff"])["can_revoke"]
        )
        self.assertEqual(
            self.e(
                "select actor_profile_id,safe_values from S.audit_actions where organization_id=:o and action='organization.owner_transferred'",
                {"o": i["org"]},
            ),
            [
                (
                    i["owner"],
                    {"previous_profile_id": i["owner"], "new_profile_id": i["other"]},
                )
            ],
        )

    def test_two_concurrent_transfers_one_winner(self):
        i = self.ids
        barrier = Barrier(2)

        def run(new):
            barrier.wait(timeout=10)
            try:
                self.core.transfer_primary(i["owner"], i["org"], i["owner"], new, NOW)
                return "ok"
            except CoreError as e:
                return e.code

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(run, [i["client"], i["other"]]))
        self.assertEqual(sorted(result), ["ok", "stale_owner"])
        self.assertEqual(
            self.e(
                "select count(*) from S.organization_owners where organization_id=:o and is_primary and is_active",
                {"o": i["org"]},
            ),
            [(1,)],
        )
        self.assertEqual(
            self.e(
                "select count(*) from S.audit_actions where organization_id=:o and action='organization.owner_transferred'",
                {"o": i["org"]},
            ),
            [(1,)],
        )

    def test_transfer_failure_rolls_back(self):
        i = self.ids
        with patch.object(
            self.core, "_audit", side_effect=RuntimeError("synthetic audit failure")
        ):
            with self.assertRaises(RuntimeError):
                self.core.transfer_primary(
                    i["owner"], i["org"], i["owner"], i["other"], NOW
                )
        self.assertEqual(
            self.e(
                "select profile_id from S.organization_owners where organization_id=:o and is_primary and is_active",
                {"o": i["org"]},
            ),
            [(i["owner"],)],
        )
        self.assertEqual(
            self.e(
                "select count(*) from S.audit_actions where organization_id=:o and action='organization.owner_transferred'",
                {"o": i["org"]},
            ),
            [(0,)],
        )

    def test_closed_org_requires_new_primary_when_restoring(self):
        i = self.ids
        self.core.set_organization_active(i["owner"], i["org"], False, NOW)
        self.e(
            "update S.organization_owners set is_primary=false,is_active=false where organization_id=:o",
            {"o": i["org"]},
        )
        self.expect_pg(
            self.mig,
            lambda c: c.execute(
                update(m.organizations)
                .where(m.organizations.c.id == i["org"])
                .values(is_active=True)
            ),
            "23514",
        )
        with self.mig.begin() as c:
            c.execute(
                update(m.organizations)
                .where(m.organizations.c.id == i["org"])
                .values(is_active=True)
            )
            c.execute(
                insert(m.owners).values(
                    organization_id=i["org"], profile_id=i["other"], is_primary=True
                )
            )
        self.assertTrue(
            self.core.staff_access(i["other"], i["org"], i["staff"])["can_revoke"]
        )

    def test_concurrent_closed_interval_guard(self):
        i = self.ids
        gate = Barrier(2)
        day = DAY + timedelta(days=2)

        def run(kind):
            gate.wait(timeout=10)
            try:
                with self.app.begin() as c:
                    c.execute(
                        insert(m.exceptions).values(
                            organization_id=i["org"],
                            staff_id=i["staff"],
                            local_date=day,
                            kind=kind,
                            start_minute=None if kind == "closed" else 600,
                            end_minute=None if kind == "closed" else 660,
                        )
                    )
                return "ok"
            except DBAPIError as e:
                return e.orig.sqlstate

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(run, ["closed", "block"]))
        self.assertEqual(sorted(result), ["23514", "ok"])
        self.assertEqual(
            self.e(
                "select count(*) from S.schedule_exceptions where organization_id=:o and local_date=:d",
                {"o": i["org"], "d": day},
            ),
            [(1,)],
        )

    def security_fixture(self, profile):
        # Actual clock for session expiry; all credentials are synthetic digests.
        now = datetime.now(UTC) - timedelta(seconds=30)
        with self.mig.begin() as c:
            link = c.execute(
                insert(m.channels)
                .values(
                    profile_id=profile,
                    channel="email",
                    external_user_id=f"synthetic-{profile}@example.invalid",
                )
                .returning(m.channels.c.id)
            ).scalar_one()
            self.e(
                "update S.channel_links set verified_at=:t where id=:l",
                {"t": now, "l": link},
                conn=c,
            )
            session = self.e(
                """insert into S.profile_sessions(profile_id,link_id,token_digest,issued_at,expires_at)
                values(:p,:l,:dg,:t,:ex) returning id""",
                {
                    "p": profile,
                    "l": link,
                    "dg": digest(f"s-{profile}"),
                    "t": now + timedelta(seconds=1),
                    "ex": now + timedelta(hours=1),
                },
                conn=c,
            ).scalar_one()
            request = self.e(
                """insert into S.login_requests(profile_id,request_digest,issued_at,expires_at,approved_profile_id,approved_session_id,approved_at)
                values(:p,:dg,:t,:ex,:p,:s,:a) returning id""",
                {
                    "p": profile,
                    "dg": digest(f"qr-{profile}"),
                    "t": now,
                    "ex": now + timedelta(minutes=5),
                    "s": session,
                    "a": now + timedelta(seconds=2),
                },
                conn=c,
            ).scalar_one()
            self.e(
                "insert into S.security_factors(profile_id,kind,created_at) values(:p,'totp',:t)",
                {"p": profile, "t": now},
                conn=c,
            )
            set_id = self.e(
                "insert into S.recovery_code_sets(profile_id,issued_at) values(:p,:t) returning id",
                {"p": profile, "t": now},
                conn=c,
            ).scalar_one()
            for ordinal in range(1, 11):
                self.e(
                    "insert into S.recovery_codes(set_id,ordinal,code_digest) values(:s,:o,:dg)",
                    {"s": set_id, "o": ordinal, "dg": digest(f"r-{profile}-{ordinal}")},
                    conn=c,
                )
            handle = self.e(
                "insert into S.calendar_subscription_handles(profile_id,token_digest,issued_at) values(:p,:d,:t) returning id",
                {"p": profile, "d": digest(f"cal-{profile}"), "t": now},
                conn=c,
            ).scalar_one()
            self.e(
                "insert into S.login_events(profile_id,occurred_at,kind) values(:p,:t,'synthetic_login')",
                {"p": profile, "t": now},
                conn=c,
            )
        return now, link, session, request, set_id, handle

    def test_security_verified_link_and_private_data(self):
        i = self.ids
        now, link, session, request, set_id, handle = self.security_fixture(i["client"])
        self.assertEqual(
            self.e(
                "select id from S.active_profile_sessions where profile_id=:p",
                {"p": i["client"]},
            ),
            [(session,)],
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                """insert into S.profile_sessions(profile_id,link_id,token_digest,issued_at,expires_at)
          values(:p,:l,:dg,:t,:ex)""",
                {
                    "p": i["other"],
                    "l": link,
                    "dg": digest("wrong"),
                    "t": now + timedelta(seconds=1),
                    "ex": now + timedelta(hours=1),
                },
                conn=c,
            ),
            "42501",
        )
        self.assertEqual(
            self.e(
                "select device_label,approximate_location from S.login_events where profile_id=:p",
                {"p": i["client"]},
            ),
            [(None, None)],
        )
        self.expect_pg(
            self.mig,
            lambda c: c.execute(
                insert(m.channels).values(
                    profile_id=i["other"],
                    channel="email",
                    external_user_id=f"synthetic-{i['client']}@example.invalid",
                )
            ),
            "23505",
        )

    def test_recovery_exact_ten_and_two_concurrent_consumes(self):
        i = self.ids
        now, link, session, request, set_id, handle = self.security_fixture(i["client"])
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "insert into S.recovery_code_sets(profile_id,issued_at) values(:p,:t)",
                {"p": i["other"], "t": now},
                conn=c,
            ),
            "23514",
        )
        gate = Barrier(2)

        def consume(_):
            gate.wait(timeout=10)
            return self.e(
                "update S.recovery_codes set used_at=:t where set_id=:id and ordinal=1 and used_at is null",
                {"t": now + timedelta(seconds=5), "id": set_id},
            )

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(consume, range(2))), [0, 1])
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "update S.recovery_codes set used_at=null where set_id=:id and ordinal=1",
                {"id": set_id},
                conn=c,
            ),
            "23514",
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "delete from S.recovery_codes where set_id=:id and ordinal=1",
                {"id": set_id},
                conn=c,
            ),
            "23514",
        )
        self.e(
            "update S.recovery_code_sets set revoked_at=:t where id=:id",
            {"t": now + timedelta(seconds=10), "id": set_id},
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "update S.recovery_code_sets set revoked_at=null where id=:id",
                {"id": set_id},
                conn=c,
            ),
            "23514",
        )

    def test_block_and_reenable_never_resurrect(self):
        i = self.ids
        now, link, session, request, set_id, handle = self.security_fixture(i["client"])
        with self.app.begin() as c:
            c.execute(
                update(m.profiles)
                .where(m.profiles.c.id == i["client"])
                .values(is_active=False)
            )
        self.assertEqual(
            self.e(
                "select count(*) from S.active_profile_sessions where profile_id=:p",
                {"p": i["client"]},
            ),
            [(0,)],
        )
        self.assertTrue(
            self.e(
                "select revoked_at is not null from S.login_requests where id=:r",
                {"r": request},
            )[0][0]
        )
        with self.app.begin() as c:
            c.execute(
                update(m.profiles)
                .where(m.profiles.c.id == i["client"])
                .values(is_active=True)
            )
        self.assertEqual(
            self.e(
                "select count(*) from S.active_profile_sessions where profile_id=:p",
                {"p": i["client"]},
            ),
            [(0,)],
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "update S.profile_sessions set revoked_at=null where id=:s",
                {"s": session},
                conn=c,
            ),
            "23514",
        )

    def test_session_revoke_and_one_time_request(self):
        i = self.ids
        now, link, session, request, set_id, handle = self.security_fixture(i["client"])
        self.e(
            "update S.login_requests set consumed_at=:t where id=:r and consumed_at is null",
            {"t": now + timedelta(seconds=3), "r": request},
        )
        self.assertEqual(
            self.e(
                "update S.login_requests set consumed_at=:t where id=:r and consumed_at is null",
                {"t": now + timedelta(seconds=4), "r": request},
            ),
            0,
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "update S.login_requests set consumed_at=null where id=:r",
                {"r": request},
                conn=c,
            ),
            "23514",
        )
        other = self.e(
            """insert into S.login_requests(profile_id,request_digest,issued_at,expires_at,approved_profile_id,approved_session_id,approved_at)
          values(:p,:dg,:t,:ex,:p,:s,:a) returning id""",
            {
                "p": i["client"],
                "dg": digest(f"qr2-{i['client']}"),
                "t": now,
                "ex": now + timedelta(minutes=5),
                "s": session,
                "a": now + timedelta(seconds=2),
            },
        )[0][0]
        self.e(
            "update S.profile_sessions set revoked_at=:t where id=:s",
            {"t": now + timedelta(seconds=5), "s": session},
        )
        self.assertTrue(
            self.e(
                "select revoked_at is not null from S.login_requests where id=:r",
                {"r": other},
            )[0][0]
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "update S.login_requests set consumed_at=:t where id=:r",
                {"t": now + timedelta(seconds=6), "r": other},
                conn=c,
            ),
            "23514",
        )

    def test_last_verified_link_and_concurrent_unlinks(self):
        i = self.ids
        now, link, session, request, set_id, handle = self.security_fixture(i["client"])
        self.expect_pg(
            self.mig,
            lambda c: c.execute(
                update(m.channels)
                .where(m.channels.c.id == link)
                .values(is_active=False)
            ),
            "23514",
        )
        with self.mig.begin() as c:
            second = ident(
                c,
                m.channels,
                profile_id=i["client"],
                channel="phone",
                external_user_id=f"synthetic-mobile-{i['client']}",
            )
            self.e(
                "update S.channel_links set verified_at=:t where id=:l",
                {"t": now, "l": second},
                conn=c,
            )
        gate = Barrier(2)

        def unlink(lid):
            gate.wait(timeout=10)
            try:
                with self.mig.begin() as c:
                    c.execute(
                        update(m.channels)
                        .where(m.channels.c.id == lid)
                        .values(is_active=False)
                    )
                return "ok"
            except DBAPIError as e:
                return e.orig.sqlstate

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(unlink, [link, second])), ["23514", "ok"])
        self.assertEqual(
            self.e(
                "select count(*) from S.channel_links where profile_id=:p and verified_at is not null and is_active",
                {"p": i["client"]},
            ),
            [(1,)],
        )

    def test_same_phone_sms_not_independent_and_qr_bound_to_session(self):
        i = self.ids
        now, link, session, request, set_id, handle = self.security_fixture(i["client"])
        with self.mig.begin() as c:
            phone = ident(
                c,
                m.channels,
                profile_id=i["client"],
                channel="phone",
                external_user_id=f"synthetic-number-{i['client']}",
            )
            self.e(
                "update S.channel_links set verified_at=:t where id=:l",
                {"t": now, "l": phone},
                conn=c,
            )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                """insert into S.profile_sessions(profile_id,link_id,token_digest,issued_at,expires_at,second_factor_at,second_factor_kind)
            values(:p,:l,:dg,:i,:ex,:a,'sms')""",
                {
                    "p": i["client"],
                    "l": phone,
                    "dg": digest(f"sms-{i['client']}"),
                    "i": now + timedelta(seconds=1),
                    "ex": now + timedelta(hours=1),
                    "a": now + timedelta(seconds=2),
                },
                conn=c,
            ),
            "23514",
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                """insert into S.login_requests(profile_id,request_digest,issued_at,expires_at,approved_profile_id,approved_session_id,approved_at)
          values(:p,:dg,:t,:ex,:p,:s,:a)""",
                {
                    "p": i["other"],
                    "dg": digest(f"wrong-qr-{i['client']}"),
                    "t": now,
                    "ex": now + timedelta(minutes=5),
                    "s": session,
                    "a": now + timedelta(seconds=2),
                },
                conn=c,
            ),
            "42501",
        )
        self.expect_pg(
            self.mig,
            lambda c: self.e(
                "update S.login_requests set consumed_at=:t where id=:r",
                {"t": now + timedelta(minutes=6), "r": request},
                conn=c,
            ),
            "23514",
        )
        self.assertEqual(
            self.e(
                "select consumed_at from S.login_requests where id=:r", {"r": request}
            ),
            [(None,)],
        )

    def test_delete_rollback_redaction_and_relationships(self):
        i = self.ids
        now, link, session, request, set_id, handle = self.security_fixture(i["client"])
        self.e(
            "update S.bookings set client_phone='synthetic-contact' where id=:b",
            {"b": i["bid"]},
        )
        self.e(
            "update S.client_cards set phone='synthetic-contact' where profile_id=:p",
            {"p": i["client"]},
        )
        extra = self.core.create_organization(i["owner"], "Second org", "UTC", NOW)
        staff = self.core.create_staff(
            i["owner"], extra, "Client as staff", NOW, i["client"]
        )
        member = self.core.grant_own_schedule(i["owner"], extra, staff, NOW)
        with self.mig.connect() as c:
            before = data_snapshot(c, self.t.schema, ALL_TABLES)
        with self.assertRaises(RuntimeError):
            delete_profile_variant(
                i["client"], NOW, contact_mode="redact", fail_after_unlink=True
            )
        with self.mig.connect() as c:
            self.assertEqual(data_snapshot(c, self.t.schema, ALL_TABLES), before)
        delete_profile_variant(i["client"], NOW, contact_mode="redact")
        self.assertEqual(
            self.e(
                "select count(*) from S.user_profiles where id=:p", {"p": i["client"]}
            ),
            [(0,)],
        )
        self.assertEqual(
            self.e(
                "select client_profile_id,client_name,client_phone,version,service_price_kopecks from S.bookings where id=:b",
                {"b": i["bid"]},
            ),
            [(None, "Удалённый профиль", None, 2, 250000)],
        )
        self.assertEqual(
            self.e(
                "select profile_id,phone from S.client_cards where id=(select client_card_id from S.bookings where id=:b)",
                {"b": i["bid"]},
            ),
            [(None, None)],
        )
        self.assertEqual(
            self.e("select profile_id from S.staff where id=:s", {"s": staff}),
            [(None,)],
        )
        self.assertEqual(
            self.e("select count(*) from S.employees where id=:m", {"m": member}),
            [(0,)],
        )
        self.assertTrue(
            self.core.staff_access(i["owner"], i["org"], i["staff"])["can_revoke"]
        )
        self.assertEqual(
            self.e(
                "select count(*) from S.booking_history where booking_id=:b",
                {"b": i["bid"]},
            ),
            [(2,)],
        )
        self.assertEqual(
            self.e(
                "select count(*) from S.booking_history where actor_profile_id=:p",
                {"p": i["client"]},
            ),
            [(0,)],
        )
        for table, col in [
            ("channel_links", "profile_id"),
            ("profile_sessions", "profile_id"),
            ("login_requests", "profile_id"),
            ("security_factors", "profile_id"),
            ("recovery_code_sets", "profile_id"),
            ("login_events", "profile_id"),
            ("booking_operations", "actor_profile_id"),
            ("notification_intents", "recipient_profile_id"),
        ]:
            self.assertEqual(
                self.e(
                    f"select count(*) from S.{table} where {col}=:p", {"p": i["client"]}
                ),
                [(0,)],
                table,
            )
        self.assertEqual(
            self.e(
                "select count(*) from S.recovery_codes where set_id=:id", {"id": set_id}
            ),
            [(0,)],
        )
        self.assertEqual(
            self.e(
                "select profile_id,revoked_at is not null from S.calendar_subscription_handles where id=:h",
                {"h": handle},
            ),
            [(None, True)],
        )
        self.expect_core(lambda: self.core.my_bookings(i["client"]), "unauthenticated")

    def test_delete_requires_transfer_or_close_and_retention_explicit(self):
        i = self.ids
        self.expect_core(
            lambda: delete_profile_variant(i["owner"], NOW, contact_mode="redact"),
            "primary_owner_requires_transfer_or_close",
        )
        self.core.transfer_primary(i["owner"], i["org"], i["owner"], i["other"], NOW)
        delete_profile_variant(i["owner"], NOW, contact_mode="retain")
        self.assertEqual(
            self.e(
                "select count(*) from S.user_profiles where id=:p", {"p": i["owner"]}
            ),
            [(0,)],
        )
        self.assertTrue(
            self.core.staff_access(i["other"], i["org"], i["staff"])["can_revoke"]
        )
        self.e(
            "update S.bookings set client_phone='synthetic-retention' where id=:b",
            {"b": i["bid"]},
        )
        delete_profile_variant(i["client"], NOW, contact_mode="retain")
        self.assertEqual(
            self.e(
                "select client_profile_id,client_phone from S.bookings where id=:b",
                {"b": i["bid"]},
            ),
            [(None, "synthetic-retention")],
        )

    def test_delete_last_owner_after_close_preserves_other_client(self):
        i = self.ids
        self.core.cancel(i["client"], i["org"], i["bid"], 2, "close-cancel", NOW)
        self.core.set_organization_active(i["owner"], i["org"], False, NOW)
        delete_profile_variant(i["owner"], NOW, contact_mode="redact")
        self.assertEqual(
            self.e(
                "select count(*) from S.user_profiles where id=:p", {"p": i["owner"]}
            ),
            [(0,)],
        )
        self.assertEqual(
            self.e(
                "select is_active from S.organizations where id=:o", {"o": i["org"]}
            ),
            [(False,)],
        )
        self.assertEqual(
            self.e(
                "select count(*) from S.organization_owners where organization_id=:o",
                {"o": i["org"]},
            ),
            [(0,)],
        )
        self.assertEqual(self.core.my_bookings(i["client"])[0]["status"], "cancelled")
        self.assertEqual(
            len(self.core.booking_history(i["client"], i["org"], i["bid"])), 3
        )

    def test_personal_history_after_org_closed(self):
        i = self.ids
        # Seed historical completed state directly; completion workflow is not part of 2.13.
        self.e("update S.bookings set status='completed' where id=:b", {"b": i["bid"]})
        self.core.set_organization_active(
            i["owner"], i["org"], False, NOW + timedelta(days=5)
        )
        events = self.core.my_bookings_page(
            i["client"], NOW + timedelta(days=5), "history", None, 50
        )["items"]
        self.assertEqual(
            [(b["id"], b["status"], b["service_price_kopecks"]) for b in events],
            [(i["bid"], "completed", 250000)],
        )
        self.assertEqual(
            len(self.core.booking_history(i["client"], i["org"], i["bid"])), 2
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
