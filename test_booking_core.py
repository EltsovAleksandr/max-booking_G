"""Pure and opt-in real PostgreSQL tests for stage 2.12."""

import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from sqlalchemy import event, func, insert, select, text
from sqlalchemy.exc import IntegrityError
from backend.booking_core import schema as m
from backend.booking_core.audit_database import create_test_schema, test_engine
from backend.booking_core.service import BookingCore, CoreError, ident
from backend.booking_core.time_rules import (
    covers,
    eligible,
    free_starts,
    local_instants,
    working_intervals,
    zone,
)

NOW = datetime(2027, 1, 1, 0, tzinfo=UTC)
DAY = date(2027, 1, 2)
START = datetime(2027, 1, 2, 6, tzinfo=UTC)


class TimeRulesTest(unittest.TestCase):
    def test_schedule_break_and_replace(self):
        tz = zone("Europe/Moscow")
        work = working_intervals(DAY, tz, [(540, 1080)], [("block", 780, 840)])
        slots = free_starts(
            DAY,
            tz,
            NOW,
            60,
            work,
            [(START + timedelta(hours=1), START + timedelta(hours=2))],
        )
        self.assertIn(START, slots)
        self.assertNotIn(START + timedelta(hours=1), slots)
        self.assertIn(START + timedelta(hours=2), slots)
        self.assertNotIn(START + timedelta(hours=3, minutes=15), slots)
        self.assertIn(START + timedelta(hours=5), slots)
        self.assertEqual(
            working_intervals(DAY, tz, [], [("replace", 540, 600)]),
            [(START, START + timedelta(hours=1))],
        )
        self.assertEqual(
            working_intervals(DAY, tz, [(540, 600)], [("closed", None, None)]), []
        )

    def test_dst_spring_and_repeat(self):
        tz = zone("Europe/Berlin")
        spring = date(2027, 3, 28)
        autumn = date(2027, 10, 31)
        self.assertEqual(local_instants(spring, 150, tz), ())
        instants = local_instants(autumn, 150, tz)
        self.assertEqual(len(instants), 2)
        self.assertEqual(instants[1] - instants[0], timedelta(hours=1))
        spring_work = working_intervals(spring, tz, [(60, 240)], [])
        self.assertEqual(
            sum((b - a for a, b in spring_work), timedelta()), timedelta(hours=2)
        )
        autumn_work = working_intervals(autumn, tz, [(60, 240)], [])
        self.assertEqual(
            sum((b - a for a, b in autumn_work), timedelta()), timedelta(hours=4)
        )

    def test_boundary_and_utc_date(self):
        for name in (
            "Europe/Moscow",
            "Asia/Yekaterinburg",
            "Asia/Novosibirsk",
            "Asia/Vladivostok",
            "UTC",
        ):
            tz = zone(name)
            d = date(2027, 1, 3)
            start = local_instants(d, 1380, tz)[0]
            work = working_intervals(d, tz, [(1380, 1440)], [])
            self.assertTrue(covers(work, start, start + timedelta(minutes=59), tz))
            self.assertFalse(covers(work, start, start + timedelta(hours=1), tz))
            self.assertFalse(
                covers(work, start, start + timedelta(hours=1, minutes=1), tz)
            )
        self.assertTrue(eligible(NOW + timedelta(hours=1), NOW, zone("UTC")))
        self.assertFalse(eligible(NOW + timedelta(minutes=45), NOW, zone("UTC")))
        self.assertFalse(eligible(NOW + timedelta(days=31), NOW, zone("UTC")))
        self.assertFalse(
            eligible(NOW + timedelta(hours=1, seconds=1), NOW, zone("UTC"))
        )

    def test_reject_invalid_timezone_and_test_target(self):
        for name in ("MSK", "CET", "+03:00", "Invalid/Zone"):
            with self.assertRaises(ValueError):
                zone(name)
        with self.assertRaises(ValueError):
            test_engine("booking_core_0123456789ab", {})
        with self.assertRaises(ValueError):
            test_engine(
                "public", {"BOOKING_CORE_TESTS": "1", "BOOKING_PG_TARGET": "test"}
            )


@unittest.skipUnless(
    os.getenv("BOOKING_CORE_TESTS") == "1", "explicit isolated PG core tests disabled"
)
class PostgreSQLCoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.schema = create_test_schema()
        cls.core = BookingCore(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()  # preserve synthetic schema for independent inspection

    def setUp(self):
        with self.engine.begin() as c:
            self.owner, self.client, self.master, self.other = [
                ident(c, m.profiles, display_name=x)
                for x in ("Owner", "Client", "Master", "Other")
            ]
        self.org = self.core.create_organization(
            self.owner, "Synthetic", "Europe/Moscow", NOW
        )
        self.staff = self.core.create_staff(
            self.owner, self.org, "Master", NOW, self.master
        )
        self.service = self.core.create_service(
            self.owner, self.org, "Service", 60, 1000, NOW
        )
        self.core.assign(self.owner, self.org, self.staff, self.service, NOW)
        self.member = self.core.grant_own_schedule(
            self.owner, self.org, self.staff, NOW
        )
        self.core.set_weekly(
            self.owner, self.org, self.staff, [(DAY.isoweekday(), 540, 1080)], NOW
        )

    def _create(
        self,
        actor,
        org,
        staff,
        service,
        start,
        name,
        phone,
        key,
        now,
        *,
        offer_token=None,
    ):
        offer_token = (
            offer_token or self.core.offer_for(actor, org, staff, service)["token"]
        )
        return self.core.create_booking(
            actor,
            org,
            staff,
            service,
            start,
            name,
            phone,
            key,
            now,
            offer_token=offer_token,
        )

    def booking(self, start=START, key="create", actor=None, offer_token=None):
        return self._create(
            actor or self.client,
            self.org,
            self.staff,
            self.service,
            start,
            "Synthetic client",
            None,
            key,
            NOW,
            offer_token=offer_token,
        )

    def available(self):
        return self.core.availability(
            self.client, self.org, self.staff, self.service, DAY, NOW
        )

    def rejected(self, code, call):
        with self.assertRaises(CoreError) as ctx:
            call()
        self.assertEqual(ctx.exception.code, code)

    def test_create_move_cancel_history_and_replay(self):
        start2 = START + timedelta(hours=2)
        self.assertIn(START, self.available())
        b = self.booking()
        self.assertNotIn(START, self.available())
        self.assertTrue(self.booking()["replayed"])
        self.assertEqual(len(self.core.my_bookings(self.client)), 1)
        self.assertEqual(self.core.calendar(self.owner, self.org)[0]["id"], b["id"])
        self.assertEqual(
            self.core.calendar(self.master, self.org)[0]["label"], "Занято"
        )
        self.assertNotIn("client_name", self.core.calendar(self.master, self.org)[0])
        b2 = self.core.reschedule(
            self.client, self.org, b["id"], 1, start2, "move", NOW
        )
        self.assertEqual(b2["version"], 2)
        self.assertIn(START, self.available())
        self.assertNotIn(start2, self.available())
        b3 = self.core.cancel(self.client, self.org, b["id"], 2, "cancel", NOW)
        self.assertEqual(b3["version"], 3)
        self.assertIn(start2, self.available())
        self.assertEqual(
            self.core.cancel(self.client, self.org, b["id"], 2, "cancel", NOW)[
                "version"
            ],
            3,
        )
        self.assertEqual(self.booking()["status"], "cancelled")
        self.assertEqual(
            [
                x["kind"]
                for x in self.core.booking_history(self.client, self.org, b["id"])
            ],
            ["created", "rescheduled", "cancelled"],
        )
        self.rejected(
            "operation_conflict", lambda: self.booking(START + timedelta(hours=3))
        )
        self.rejected(
            "stale_version",
            lambda: self.core.reschedule(
                self.client, self.org, b["id"], 1, start2, "late", NOW
            ),
        )

    def test_database_overlap_and_cross_org_fk(self):
        b = self.booking()
        with self.engine.connect() as c:
            original = dict(
                c.execute(select(m.bookings).where(m.bookings.c.id == b["id"]))
                .mappings()
                .one()
            )
        original.pop("id")
        for changed, expected in (
            (
                {
                    "starts_at": START + timedelta(minutes=15),
                    "ends_at": START + timedelta(minutes=75),
                },
                "23P01",
            ),
            ({"service_duration_minutes": 42}, "23514"),
        ):
            with self.assertRaises(IntegrityError) as ctx:
                with self.engine.begin() as c:
                    c.execute(insert(m.bookings).values(**{**original, **changed}))
            self.assertEqual(ctx.exception.orig.sqlstate, expected)
        other_org = self.core.create_organization(
            self.other, "Other", "Europe/Moscow", NOW
        )
        with self.assertRaises(IntegrityError) as ctx:
            with self.engine.begin() as c:
                c.execute(
                    insert(m.bookings).values(
                        **{
                            **original,
                            "organization_id": other_org,
                            "starts_at": START + timedelta(hours=3),
                            "ends_at": START + timedelta(hours=4),
                        }
                    )
                )
        self.assertEqual(ctx.exception.orig.sqlstate, "23503")
        # Adjacent is legal.
        self.assertEqual(
            self.booking(START + timedelta(hours=1), "adjacent")["status"], "confirmed"
        )

    def test_schedule_conflict_atomic_and_closed(self):
        b = self.booking()
        self.rejected(
            "schedule_conflict",
            lambda: self.core.set_weekly(self.owner, self.org, self.staff, [], NOW),
        )
        self.rejected(
            "schedule_conflict",
            lambda: self.core.set_exceptions(
                self.owner, self.org, self.staff, DAY, [("closed", None, None)], NOW
            ),
        )
        self.rejected(
            "closed_conflict",
            lambda: self.core.set_exceptions(
                self.owner,
                self.org,
                self.staff,
                DAY,
                [("closed", None, None), ("block", 1, 2)],
                NOW,
            ),
        )
        self.assertNotIn(START, self.available())
        self.rejected(
            "future_bookings_timezone",
            lambda: self.core.change_timezone(self.owner, self.org, "UTC", NOW),
        )
        self.core.cancel(self.client, self.org, b["id"], 1, "cancel", NOW)
        self.core.set_exceptions(
            self.owner, self.org, self.staff, DAY, [("closed", None, None)], NOW
        )
        self.assertEqual(self.available(), [])
        self.core.set_exceptions(
            self.owner, self.org, self.staff, DAY, [("replace", 540, 600)], NOW
        )
        self.assertEqual(self.available(), [START])

    def test_conflicting_move_preserves_original(self):
        b = self.booking()
        self.booking(START + timedelta(hours=2), "other", self.other)
        self.rejected(
            "overlap",
            lambda: self.core.reschedule(
                self.client,
                self.org,
                b["id"],
                1,
                START + timedelta(hours=2),
                "collision",
                NOW,
            ),
        )
        self.assertEqual(
            self.core.my_bookings(self.client)[0]["starts_at"], START.isoformat()
        )
        self.assertEqual(
            len(self.core.booking_history(self.client, self.org, b["id"])), 1
        )

    def test_rights_and_owner_notification(self):
        b = self.booking()
        self.rejected("forbidden", lambda: self.core.calendar(self.other, self.org))
        self.rejected(
            "not_found",
            lambda: self.core.cancel(self.other, self.org, b["id"], 1, "foreign", NOW),
        )
        self.rejected(
            "forbidden", lambda: self.core.client_cards(self.master, self.org)
        )
        self.core.revoke_access(
            self.owner, self.org, self.staff, self.master, self.member, NOW
        )
        self.rejected("forbidden", lambda: self.core.calendar(self.master, self.org))
        self.core.reschedule(
            self.owner,
            self.org,
            b["id"],
            1,
            START + timedelta(hours=2),
            "owner_move",
            NOW,
        )
        with self.engine.connect() as c:
            out = (
                c.execute(
                    select(m.outbox).where(
                        m.outbox.c.booking_id == b["id"],
                        m.outbox.c.kind == "rescheduled",
                    )
                )
                .mappings()
                .one()
            )
            self.assertEqual(out["recipient_profile_id"], self.client)
            self.assertEqual(out["kind"], "rescheduled")
            self.assertEqual(out["booking_version"], 2)
        self.assertEqual(len(self.core.my_bookings(self.client)), 1)

    def test_lead_cancel_and_timezone(self):
        self.rejected(
            "outside_booking_window",
            lambda: self._create(
                self.client,
                self.org,
                self.staff,
                self.service,
                NOW + timedelta(minutes=15),
                "Synthetic",
                None,
                "bad",
                NOW,
            ),
        )
        b = self.booking()
        self.rejected(
            "cancellation_window",
            lambda: self.core.cancel(
                self.client, self.org, b["id"], 1, "late", START - timedelta(minutes=59)
            ),
        )
        self.assertEqual(
            self.core.cancel(
                self.client, self.org, b["id"], 1, "exact", START - timedelta(hours=1)
            )["status"],
            "cancelled",
        )

    def test_concurrent_offer_change_and_confirmation_atomic(self):
        quote = self.core.offer_for(self.client, self.org, self.staff, self.service)[
            "token"
        ]
        gate = threading.Barrier(2)

        def confirm():
            gate.wait(timeout=10)
            try:
                return self.booking(offer_token=quote)
            except CoreError as exc:
                self.assertEqual(exc.code, "offer_changed")
                return None

        def edit():
            gate.wait(timeout=10)
            self.core.edit_service(
                self.owner, self.org, self.service, "Changed", 90, 4100, True, NOW
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = pool.submit(confirm)
            update_result = pool.submit(edit)
            confirmed = result.result(timeout=15)
            update_result.result(timeout=15)
        actual = self.core.my_bookings(self.client)
        if confirmed is not None:
            self.assertEqual(
                (
                    confirmed["service_price_kopecks"],
                    confirmed["service_duration_minutes"],
                ),
                (1000, 60),
            )
            self.assertEqual(len(actual), 1)
            replay = self.booking(offer_token=quote)
            self.assertTrue(replay["replayed"])
            self.rejected(
                "operation_conflict",
                lambda: self.booking(
                    offer_token=self.core.offer_for(
                        self.client, self.org, self.staff, self.service
                    )["token"]
                ),
            )
        else:
            self.assertEqual(actual, [])
        current = self.core.offer_for(self.client, self.org, self.staff, self.service)
        self.assertEqual(
            (current["price_kopecks"], current["duration_minutes"]), ("4100", 90)
        )

    def test_same_operation_concurrent_and_noop(self):
        gate = threading.Barrier(8)

        def run(_):
            gate.wait(timeout=10)
            return self.booking()

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(run, range(8)))
        self.assertEqual(len({b["id"] for b in results}), 1)
        self.assertEqual(sum(not b["replayed"] for b in results), 1)
        b = results[0]
        no_change = self.core.reschedule(
            self.client, self.org, b["id"], 1, START, "same", NOW
        )
        self.assertEqual(no_change["version"], 1)
        self.assertEqual(
            len(self.core.booking_history(self.client, self.org, b["id"])), 1
        )

    def test_100_concurrent_attempts(self):
        with self.engine.begin() as c:
            clients = [
                ident(c, m.profiles, display_name="Synthetic") for _ in range(100)
            ]
        offers = [
            self.core.offer_for(a, self.org, self.staff, self.service)["token"]
            for a in clients
        ]
        gate = threading.Barrier(100)
        pids = set()
        lock = threading.Lock()

        def connected(dbapi_conn, _):
            with lock:
                pids.add(dbapi_conn.info.backend_pid)

        event.listen(self.engine, "connect", connected)

        def run(i):
            gate.wait(timeout=20)
            try:
                self.booking(key=f"race-{i}", actor=clients[i], offer_token=offers[i])
                return "ok"
            except CoreError as exc:
                return exc.code

        start = time.perf_counter()
        try:
            with ThreadPoolExecutor(max_workers=100) as pool:
                result = list(pool.map(run, range(100)))
        finally:
            event.remove(self.engine, "connect", connected)
        elapsed = time.perf_counter() - start
        self.assertEqual(result.count("ok"), 1)
        self.assertEqual(result.count("overlap"), 99)
        self.assertEqual(len(pids), 100)
        print(
            f"BOOKING_RACE count=100 independent_pids={len(pids)} success=1 overlap=99 elapsed={elapsed:.3f}s"
        )
        with self.engine.connect() as c:
            self.assertEqual(
                c.execute(
                    select(func.count())
                    .select_from(m.bookings)
                    .where(m.bookings.c.organization_id == self.org)
                ).scalar_one(),
                1,
            )

    def test_concurrent_move_cancel_atomic(self):
        b = self.booking()
        gate = threading.Barrier(2)

        def run(move):
            gate.wait(timeout=10)
            try:
                if move:
                    self.core.reschedule(
                        self.client,
                        self.org,
                        b["id"],
                        1,
                        START + timedelta(hours=2),
                        "move",
                        NOW,
                    )
                else:
                    self.core.cancel(self.client, self.org, b["id"], 1, "cancel", NOW)
                return "ok"
            except CoreError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(run, [True, False]))
        self.assertCountEqual(result, ["ok", "stale_version"])
        self.assertEqual(
            len(self.core.booking_history(self.client, self.org, b["id"])), 2
        )

    def test_concurrent_book_close_schedule_atomic(self):
        gate = threading.Barrier(2)

        def run(book):
            gate.wait(timeout=10)
            try:
                if book:
                    self.booking()
                else:
                    self.core.set_exceptions(
                        self.owner,
                        self.org,
                        self.staff,
                        DAY,
                        [("closed", None, None)],
                        NOW,
                    )
                return "ok"
            except CoreError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(run, [True, False]))
        self.assertEqual(result.count("ok"), 1)
        self.assertIn(
            next(r for r in result if r != "ok"),
            {"schedule_conflict", "outside_schedule"},
        )

    def test_new_engine_preserves_records(self):
        from backend.booking_core.audit_database import test_engine

        b = self.booking()
        another = test_engine(self.schema)
        try:
            self.assertEqual(
                BookingCore(another).my_bookings(self.client)[0]["id"], b["id"]
            )
        finally:
            another.dispose()

    def test_staff_service_and_org_mutations(self):
        b = self.booking()
        self.rejected(
            "future_bookings_staff",
            lambda: self.core.edit_staff(
                self.owner, self.org, self.staff, "Master", False, NOW
            ),
        )
        self.core.edit_service(
            self.owner, self.org, self.service, "New service", 30, 0, True, NOW
        )
        original = self.core.my_bookings(self.client)[0]
        self.assertEqual(original["service_price_kopecks"], 1000)
        self.assertEqual(original["service_duration_minutes"], 60)
        self.core.set_organization_active(self.owner, self.org, False, NOW)
        self.assertEqual(self.core.calendar(self.owner, self.org)[0]["id"], b["id"])
        self.assertFalse(
            any(o["id"] == self.org for o in self.core.list_organizations(self.client))
        )
        self.assertTrue(
            any(
                o["id"] == self.org and not o["is_active"]
                for o in self.core.list_organizations(self.owner)
            )
        )
        self.rejected(
            "not_found", lambda: self.booking(START + timedelta(hours=2), "paused")
        )
        self.core.cancel(self.client, self.org, b["id"], 1, "cancel", NOW)
        self.core.set_organization_active(self.owner, self.org, True, NOW)
        self.core.edit_staff(self.owner, self.org, self.staff, "Master", False, NOW)
        self.rejected("forbidden", lambda: self.core.calendar(self.master, self.org))
        self.core.edit_staff(self.owner, self.org, self.staff, "Master", True, NOW)
        self.rejected("forbidden", lambda: self.core.calendar(self.master, self.org))

    def test_actual_postgres_dst_fold(self):
        tz = zone("Europe/Berlin")
        d = date(2027, 10, 31)
        now = datetime(2027, 10, 30, 0, tzinfo=UTC)
        org = self.core.create_organization(self.owner, "Berlin", "Europe/Berlin", now)
        staff = self.core.create_staff(self.owner, org, "Master", now)
        service = self.core.create_service(self.owner, org, "Short", 30, 0, now)
        self.core.assign(self.owner, org, staff, service, now)
        self.core.set_weekly(self.owner, org, staff, [(d.isoweekday(), 60, 240)], now)
        starts = local_instants(d, 120, tz)
        options = self.core.availability(self.client, org, staff, service, d, now)
        self.assertTrue(all(x in options for x in starts))
        one = self._create(
            self.client, org, staff, service, starts[0], "Synthetic", None, "fold1", now
        )
        two = self._create(
            self.other, org, staff, service, starts[1], "Synthetic", None, "fold2", now
        )
        self.assertNotEqual(one["starts_at"], two["starts_at"])
        self.assertEqual(
            datetime.fromisoformat(two["starts_at"])
            - datetime.fromisoformat(one["starts_at"]),
            timedelta(hours=1),
        )

    def test_atomic_rollback_on_audit_failure(self):
        from unittest.mock import patch

        with patch.object(
            self.core, "_audit", side_effect=RuntimeError("synthetic failure")
        ):
            with self.assertRaises(RuntimeError):
                self.booking()
        self.assertIn(START, self.available())
        with self.engine.connect() as c:
            for table in (m.bookings, m.history, m.operations, m.outbox, m.cards):
                count = c.execute(
                    select(func.count())
                    .select_from(table)
                    .where(table.c.organization_id == self.org)
                ).scalar_one()
                self.assertEqual(count, 0)
        self.assertEqual(self.booking()["status"], "confirmed")

    def test_same_profile_different_orgs_can_book_same_time(self):
        first = self.booking()
        other_org = self.core.create_organization(
            self.other, "Other", "Europe/Moscow", NOW
        )
        other_staff = self.core.create_staff(
            self.other, other_org, "Master", NOW, self.master
        )
        other_service = self.core.create_service(
            self.other, other_org, "Service", 60, 0, NOW
        )
        self.core.assign(self.other, other_org, other_staff, other_service, NOW)
        self.core.set_weekly(
            self.other, other_org, other_staff, [(DAY.isoweekday(), 540, 1080)], NOW
        )
        second = self._create(
            self.client,
            other_org,
            other_staff,
            other_service,
            START,
            "Synthetic",
            None,
            "create",
            NOW,
        )
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(first["starts_at"], second["starts_at"])
        self.rejected("forbidden", lambda: self.core.calendar(self.owner, other_org))
        self.assertEqual(len(self.core.my_bookings(self.client)), 2)

    def test_reminder_intents_and_ics_lifecycle(self):
        from uuid import uuid4
        from icalendar import Calendar
        from backend.booking_core.calendar_export import export_own_booking

        namespace = uuid4()
        b = self._create(
            self.client,
            self.org,
            self.staff,
            self.service,
            START,
            "Synthetic client",
            "SYNTHETIC-CONTACT-CANARY",
            "ics",
            NOW,
        )

        def intent_rows():
            with self.engine.connect() as c:
                return list(
                    c.execute(
                        select(m.outbox).where(m.outbox.c.booking_id == b["id"])
                    ).mappings()
                )

        def exported():
            data = export_own_booking(
                self.core, self.client, self.org, b["id"], now=NOW, namespace=namespace
            )
            self.assertNotIn(b"Synthetic client", data)
            self.assertNotIn(b"SYNTHETIC-CONTACT-CANARY", data)
            return [x for x in Calendar.from_ical(data).walk() if x.name == "VEVENT"][0]

        original = exported()
        self.assertEqual(int(original["SEQUENCE"]), 0)
        self.assertEqual(
            len([x for x in original.subcomponents if x.name == "VALARM"]), 2
        )
        first = intent_rows()
        reminders = [r for r in first if r["kind"].startswith("reminder_")]
        self.assertEqual(
            {r["kind"] for r in reminders}, {"reminder_1440", "reminder_120"}
        )
        self.assertEqual(
            {r["due_at"] for r in reminders},
            {START - timedelta(days=1), START - timedelta(hours=2)},
        )
        self.core.reschedule(
            self.owner, self.org, b["id"], 1, START + timedelta(hours=2), "move", NOW
        )
        moved = exported()
        self.assertEqual(original["UID"], moved["UID"])
        self.assertEqual(int(moved["SEQUENCE"]), 1)
        self.assertEqual(moved.decoded("DTSTART"), START + timedelta(hours=2))
        self.assertTrue(
            all(
                r["superseded"]
                for r in intent_rows()
                if r["booking_version"] == 1 and r["kind"].startswith("reminder_")
            )
        )
        self.core.cancel(self.client, self.org, b["id"], 2, "cancel", NOW)
        cancelled = exported()
        self.assertEqual(original["UID"], cancelled["UID"])
        self.assertEqual(int(cancelled["SEQUENCE"]), 2)
        self.assertEqual(cancelled["STATUS"], "CANCELLED")
        self.assertFalse(cancelled.subcomponents)
        self.assertTrue(
            all(
                r["superseded"]
                for r in intent_rows()
                if r["kind"].startswith("reminder_")
            )
        )
        self.rejected(
            "not_found",
            lambda: export_own_booking(
                self.core, self.other, self.org, b["id"], now=NOW, namespace=namespace
            ),
        )

    def test_reminders_skip_past(self):
        short_now = START - timedelta(hours=3)
        b = self._create(
            self.client,
            self.org,
            self.staff,
            self.service,
            START,
            "Synthetic",
            None,
            "short",
            short_now,
        )
        with self.engine.connect() as c:
            kinds = set(
                c.execute(
                    select(m.outbox.c.kind).where(m.outbox.c.booking_id == b["id"])
                ).scalars()
            )
        self.assertEqual(kinds, {"created", "reminder_120"})

    def test_schema_create_drop_create(self):
        e, s = create_test_schema()
        try:

            def count():
                with e.connect() as c:
                    return c.execute(
                        text("select count(*) from pg_tables where schemaname=:s"),
                        {"s": s},
                    ).scalar_one()

            self.assertEqual(count(), len(m.metadata.tables))
            with e.begin() as c:
                m.metadata.drop_all(
                    c, checkfirst=False
                )  # only this brand-new, empty audit schema
            self.assertEqual(count(), 0)
            with e.begin() as c:
                m.metadata.create_all(c, checkfirst=False)
            self.assertEqual(count(), len(m.metadata.tables))
        finally:
            e.dispose()
