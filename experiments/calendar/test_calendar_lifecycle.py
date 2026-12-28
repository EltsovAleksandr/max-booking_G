"""Independent RFC parser and lifecycle state/operation regression tests."""
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from uuid import UUID
from zoneinfo import ZoneInfo

from icalendar import Calendar

from .calendar_changes import (BookingStatus, CalendarContent, ChangeKind,
                               DeliveryKind, Operation, Outcome)
from .calendar_lifecycle import (MAX_SEQUENCE, LifecycleError, OperationConflict,
                                 RevisionGap, SequenceExhausted, apply_operation,
                                 render_event)
from .calendar_models import EventStatus
from .calendar_validation import CalendarValidationError, local_datetime
from .example_data import DEMO_NAMESPACE
from .ics_generator import make_uid
from .lifecycle_examples import CONTENT, CREATED, MOVED, CANCELLED, example_files

UTC = timezone.utc
H = timedelta(hours=1)
M = timedelta(minutes=1)


class TestLifecycle(TestCase):
    def op(self, rev=1, kind=ChangeKind.CREATE, content=CONTENT, *,
           op_id=None, at=None, org=1, booking=100):
        return Operation(organization_id=org, booking_id=booking,
                         operation_id=str(rev) if op_id is None else op_id,
                         source_revision=rev, kind=kind, content=content,
                         occurred_at=CREATED + rev*M if at is None else at)

    def apply(self, state, op, *, now=None, namespace=DEMO_NAMESPACE):
        # Retry processing happens no earlier than the last accepted operation,
        # even though the original operation timestamp stays unchanged.
        if now is None:
            now = op.occurred_at if state is None else max(op.occurred_at, state.last_operation_at)
        return apply_operation(state, op, now=now, namespace=namespace)

    def setUp(self):
        self.creation = self.op()
        self.result = self.apply(None, self.creation)
        self.s = self.result.state

    def update(self, state=None, rev=2, at=None, **kwargs):
        return self.apply(self.s if state is None else state,
                          self.op(rev, ChangeKind.UPDATE, replace(CONTENT, **kwargs), at=at))

    def transition(self, kind, state=None, rev=2, *, at=None, op_id=None):
        return self.apply(self.s if state is None else state,
                          self.op(rev, kind, None, at=at, op_id=op_id))

    def parse(self, state=None, *, now=None, minimal=False):
        state = self.s if state is None else state
        raw = render_event(state, now=state.last_operation_at if now is None else now,
                           namespace=DEMO_NAMESPACE, minimal=minimal)
        return Calendar.from_ical(raw).walk("VEVENT")[0]

    def alarm_minutes(self, state=None, *, now=None):
        event = self.parse(state, now=now)
        return tuple(-int(a.decoded("TRIGGER").total_seconds()/60) for a in event.walk("VALARM"))

    def test_create_status(self):
        self.assertIs(self.s.crm_status, BookingStatus.CONFIRMED)
        self.assertIs(self.s.event.status, EventStatus.CONFIRMED)
        self.assertIs(self.result.outcome, Outcome.APPLIED)

    def test_create_uid(self):
        self.assertEqual(self.s.uid, make_uid(1, 100, namespace=DEMO_NAMESPACE))
        self.assertEqual(str(self.parse()["UID"]), self.s.uid)

    def test_initial_versions(self):
        self.assertEqual((self.s.source_revision, self.s.event.sequence), (1, 0))

    def test_create_timestamps(self):
        e = self.parse()
        for key in ("CREATED", "DTSTAMP", "LAST-MODIFIED"):
            self.assertEqual(e.decoded(key), self.creation.occurred_at)

    def test_create_delivery_intent(self):
        d = self.result.delivery
        self.assertIs(d.kind, DeliveryKind.CREATE)
        self.assertEqual(d.idempotency_key, f"{self.s.uid}:0")
        self.assertEqual(d.operation_id, "1")

    def test_create_repeat(self):
        r = self.apply(self.s, self.creation)
        self.assertIs(r.outcome, Outcome.DUPLICATE)
        self.assertIs(r.state, self.s)
        self.assertIsNone(r.delivery)

    def test_new_booking_uid(self):
        s2 = self.apply(None, self.op(booking=101)).state
        self.assertNotEqual(s2.uid, self.s.uid)

    def test_other_organization_uid(self):
        self.assertNotEqual(self.apply(None, self.op(org=2)).state.uid, self.s.uid)

    def test_immutable_inputs_and_results(self):
        for obj, attr, value in ((CONTENT, "summary", "x"),
                                 (self.creation, "operation_id", "x"),
                                 (self.s.event, "sequence", 99),
                                 (self.s, "source_revision", 99),
                                 (self.result.delivery, "sequence", 99)):
            with self.subTest(attr=attr), self.assertRaises(FrozenInstanceError):
                setattr(obj, attr, value)

    def test_move_next_day(self):
        r = self.update(starts_at=CONTENT.starts_at+timedelta(days=1, hours=3, minutes=30),
                        ends_at=CONTENT.ends_at+timedelta(days=1, hours=3, minutes=30), at=MOVED)
        e = self.parse(r.state)
        self.assertEqual(e.decoded("DTSTART"), datetime(2027,1,16,14,30,tzinfo=UTC))
        self.assertEqual(e.decoded("DTEND"), datetime(2027,1,16,15,30,tzinfo=UTC))
        self.assertEqual(str(e["UID"]), self.s.uid)
        self.assertEqual(r.state.event.sequence, 1)
        self.assertEqual(set(r.changed_fields), {"starts_at", "ends_at"})

    def test_move_preserves_created(self):
        r = self.update(starts_at=CONTENT.starts_at+H, ends_at=CONTENT.ends_at+H)
        e = self.parse(r.state)
        self.assertEqual(e.decoded("CREATED"), self.creation.occurred_at)
        self.assertEqual(e.decoded("LAST-MODIFIED"), r.state.last_operation_at)
        self.assertEqual(e.decoded("DTSTAMP"), e.decoded("LAST-MODIFIED"))

    def test_move_uid_and_delivery_key(self):
        r = self.update(starts_at=CONTENT.starts_at+H, ends_at=CONTENT.ends_at+H)
        self.assertEqual(r.state.uid, self.s.uid)
        self.assertEqual(str(self.parse(r.state)["UID"]), self.s.uid)
        self.assertEqual(r.delivery.idempotency_key, self.s.uid+":1")
        self.assertIs(r.delivery.kind, DeliveryKind.UPDATE)

    def test_duration_change(self):
        r = self.update(ends_at=CONTENT.ends_at+30*M)
        self.assertEqual(r.changed_fields, ("ends_at",))
        self.assertEqual(self.parse(r.state).decoded("DTEND")-self.parse(r.state).decoded("DTSTART"), 90*M)

    def test_service_change(self):
        r = self.update(service="Стрижка 2")
        self.assertIn("Стрижка 2", str(self.parse(r.state)["DESCRIPTION"]))
        self.assertEqual(r.state.uid, self.s.uid)
        self.assertEqual(r.state.event.sequence, 1)

    def test_staff_change(self):
        r = self.update(staff="Мастер №2")
        self.assertIn("Мастер №2", str(self.parse(r.state)["DESCRIPTION"]))
        self.assertEqual(r.state.event.sequence, 1)

    def test_address_change(self):
        r = self.update(address="Другой тестовый адрес")
        self.assertEqual(str(self.parse(r.state)["LOCATION"]), "Другой тестовый адрес")
        self.assertEqual(r.state.event.sequence, 1)

    def test_description_change(self):
        r = self.update(description="Публичное описание")
        self.assertIn("Публичное описание", str(self.parse(r.state)["DESCRIPTION"]))
        self.assertTrue(r.needs_delivery)

    def test_remove_optional_fields(self):
        r = self.update(address=None, staff=None, service=None, organization=None, description=None)
        self.assertNotIn("LOCATION", self.parse(r.state))
        self.assertNotIn("DESCRIPTION", self.parse(r.state))
        self.assertTrue(r.needs_delivery)

    def test_summary_change(self):
        r = self.update(summary="Публичный заголовок")
        self.assertEqual(str(self.parse(r.state)["SUMMARY"]), "Публичный заголовок")
        self.assertEqual(r.changed_fields, ("summary",))

    def test_url_change(self):
        r = self.update(url="https://example.com/public")
        self.assertEqual(str(self.parse(r.state)["URL"]), "https://example.com/public")

    def test_organization_label_change(self):
        r = self.update(organization="Студия №2")
        self.assertIn("Студия №2", str(self.parse(r.state)["DESCRIPTION"]))

    def test_atomic_multi_field_change_once(self):
        r = self.update(staff="Мастер 2", service="Услуга 2", address="Адрес 2", reminders=(60,))
        self.assertEqual(r.state.event.sequence, 1)
        self.assertEqual(set(r.changed_fields), {"staff", "service", "address", "reminders"})

    def test_no_change_consumes_only_source_revision(self):
        r = self.update()
        self.assertIs(r.outcome, Outcome.NO_CHANGE)
        self.assertEqual(r.state.source_revision, 2)
        self.assertEqual(r.state.event, self.s.event)
        self.assertFalse(r.needs_delivery)
        self.assertEqual(len(r.state.receipts), 2)

    def test_noop_same_absolute_time_other_timezone(self):
        r = self.update(starts_at=CONTENT.starts_at.astimezone(UTC), ends_at=CONTENT.ends_at.astimezone(UTC))
        self.assertIs(r.outcome, Outcome.NO_CHANGE)

    def test_noop_reminder_order(self):
        self.assertIs(self.update(reminders=(120,1440)).outcome, Outcome.NO_CHANGE)

    def test_noop_blank_optional_text(self):
        a = self.update(address=None).state
        b = self.update(a, rev=3, address="  ")
        self.assertIs(b.outcome, Outcome.NO_CHANGE)

    def test_noop_line_endings(self):
        a = self.update(description="A\r\nB").state
        b = self.update(a, rev=3, description="A\nB")
        self.assertIs(b.outcome, Outcome.NO_CHANGE)

    def test_duplicate_update(self):
        o = self.op(2, ChangeKind.UPDATE, replace(CONTENT, staff="Мастер 2"))
        a = self.apply(self.s, o)
        retry = self.apply(a.state, o)
        self.assertIs(retry.outcome, Outcome.DUPLICATE)
        self.assertIs(retry.state, a.state)
        self.assertIsNone(retry.delivery)

    def test_duplicate_retry_with_later_processing_time(self):
        retry = self.apply(self.s, self.creation, now=CREATED+timedelta(days=3))
        self.assertIs(retry.outcome, Outcome.DUPLICATE)

    def test_duplicate_normalized_content(self):
        o = self.op(2, ChangeKind.UPDATE, replace(CONTENT, starts_at=CONTENT.starts_at.astimezone(UTC)))
        a = self.apply(self.s, o)
        b = self.apply(a.state, replace(o, content=CONTENT))
        self.assertIs(b.outcome, Outcome.DUPLICATE)

    def test_duplicate_noop(self):
        o = self.op(2, ChangeKind.UPDATE)
        a = self.apply(self.s, o)
        self.assertIs(self.apply(a.state,o).outcome, Outcome.DUPLICATE)

    def test_reused_id_changed_content(self):
        with self.assertRaises(OperationConflict):
            self.apply(self.s, replace(self.creation, content=replace(CONTENT, staff="Other")))

    def test_reused_id_changed_revision(self):
        with self.assertRaises(OperationConflict):
            self.apply(self.s, replace(self.creation, source_revision=2))

    def test_reused_id_changed_timestamp(self):
        with self.assertRaises(OperationConflict):
            self.apply(self.s, replace(self.creation, occurred_at=CREATED))

    def test_reused_id_changed_kind(self):
        with self.assertRaises(OperationConflict):
            self.apply(self.s, replace(self.creation, kind=ChangeKind.CRM_ONLY, content=None))

    def test_unknown_stale_revision(self):
        a = self.update(staff="Мастер 2").state
        r = self.apply(a, self.op(1, ChangeKind.UPDATE, replace(CONTENT, staff="Old"),
                                   op_id="unknown-old", at=a.last_operation_at))
        self.assertIs(r.outcome, Outcome.STALE)
        self.assertIs(r.state, a)
        self.assertIsNone(r.delivery)

    def test_same_revision_different_id(self):
        a = self.update(staff="Мастер 2").state
        r = self.apply(a, self.op(2, ChangeKind.UPDATE, replace(CONTENT, staff="Old"), op_id="competing"))
        self.assertIs(r.outcome, Outcome.STALE)
        self.assertEqual(r.state.event.staff, "Мастер 2")

    def test_gap_rejected_then_replayed(self):
        o = self.op(3, ChangeKind.UPDATE, replace(CONTENT, staff="Мастер 3"))
        with self.assertRaises(RevisionGap):
            self.apply(self.s, o)
        a = self.update(staff="Мастер 2").state
        self.assertEqual(self.apply(a, o).state.event.staff, "Мастер 3")

    def test_chain_100_101_102_then_100(self):
        s = self.apply(None, replace(self.creation, operation_id="100")).state
        a = self.op(2, ChangeKind.UPDATE, replace(CONTENT, starts_at=CONTENT.starts_at+2*H,
                    ends_at=CONTENT.ends_at+2*H), op_id="101")
        b = self.op(3, ChangeKind.UPDATE, replace(CONTENT, starts_at=CONTENT.starts_at+4*H,
                    ends_at=CONTENT.ends_at+4*H), op_id="102")
        s = self.apply(self.apply(s,a).state,b).state
        self.assertEqual(self.parse(s).decoded("DTSTART"), datetime(2027,1,15,15,tzinfo=UTC))
        replay = self.apply(s, replace(self.creation, operation_id="100"))
        self.assertIs(replay.outcome, Outcome.DUPLICATE)
        self.assertEqual(replay.state, s)
        self.assertEqual(s.event.sequence, 2)

    def test_sequence_monotonic_across_noops(self):
        a = self.update(staff="A").state
        b = self.update(a, rev=3, staff="A").state
        c = self.update(b, rev=4, staff="B").state
        self.assertEqual([a.event.sequence,b.event.sequence,c.event.sequence], [1,1,2])
        self.assertEqual(c.source_revision, 4)

    def test_sequence_overflow_rejects_significant_change(self):
        # Boundary-state injection: avoids billions of synthetic operations.
        s = replace(self.s, event=replace(self.s.event, sequence=MAX_SEQUENCE))
        with self.assertRaises(SequenceExhausted):
            self.update(s, staff="New")
        self.assertEqual(s.event.sequence, MAX_SEQUENCE)

    def test_sequence_overflow_allows_noop(self):
        s = replace(self.s, event=replace(self.s.event, sequence=MAX_SEQUENCE))
        self.assertEqual(self.update(s).state.event.sequence, MAX_SEQUENCE)

    def test_sequence_overflow_rejects_cancel(self):
        s = replace(self.s, event=replace(self.s.event, sequence=MAX_SEQUENCE))
        with self.assertRaises(SequenceExhausted):
            self.transition(ChangeKind.CANCEL_OWNER,s)

    def test_equal_timestamp_different_revision(self):
        a = self.update(at=self.creation.occurred_at, staff="A")
        self.assertEqual(a.state.event.sequence, 1)
        self.assertEqual(a.state.event.updated_at, self.s.event.updated_at)

    def test_rollback_timestamp_rejected(self):
        with self.assertRaises(LifecycleError):
            self.update(at=CREATED, staff="A")

    def test_cancel_client(self):
        r = self.transition(ChangeKind.CANCEL_CLIENT)
        self.assertIs(r.state.crm_status, BookingStatus.CANCELLED)
        self.assertEqual(str(self.parse(r.state)["STATUS"]), "CANCELLED")
        self.assertEqual(r.state.event.sequence, 1)
        self.assertIs(r.delivery.kind, DeliveryKind.CANCEL)

    def test_cancel_owner(self):
        r = self.transition(ChangeKind.CANCEL_OWNER)
        self.assertEqual(str(self.parse(r.state)["STATUS"]), "CANCELLED")
        self.assertEqual(r.state.uid, self.s.uid)

    def test_cancel_no_alarm_even_when_future(self):
        r = self.transition(ChangeKind.CANCEL_OWNER)
        self.assertEqual(self.alarm_minutes(r.state), ())
        self.assertEqual(str(self.parse(r.state)["UID"]), self.s.uid)

    def test_cancel_no_itip_method(self):
        r = self.transition(ChangeKind.CANCEL_OWNER)
        cal = Calendar.from_ical(render_event(r.state, now=r.state.last_operation_at, namespace=DEMO_NAMESPACE))
        self.assertNotIn("METHOD", cal)
        self.assertNotIn("ORGANIZER", cal.walk("VEVENT")[0])
        self.assertNotIn("ATTENDEE", cal.walk("VEVENT")[0])

    def test_cancel_after_move(self):
        a = self.update(starts_at=CONTENT.starts_at+H, ends_at=CONTENT.ends_at+H).state
        b = self.transition(ChangeKind.CANCEL_OWNER,a, rev=3)
        self.assertEqual(b.state.event.sequence, 2)
        self.assertEqual(b.state.event.starts_at, a.event.starts_at)
        self.assertEqual(b.state.uid, self.s.uid)

    def test_cancel_duplicate_same_id(self):
        op = self.op(2,ChangeKind.CANCEL_OWNER,None)
        c = self.apply(self.s,op)
        retry = self.apply(c.state,op)
        self.assertIs(retry.outcome, Outcome.DUPLICATE)
        self.assertFalse(retry.needs_delivery)

    def test_cancel_new_id_no_new_version(self):
        c = self.transition(ChangeKind.CANCEL_OWNER).state
        retry = self.transition(ChangeKind.CANCEL_CLIENT,c,rev=3)
        self.assertIs(retry.outcome,Outcome.NO_CHANGE)
        self.assertEqual(retry.state.event.sequence,1)
        self.assertFalse(retry.needs_delivery)

    def test_move_after_cancel_rejected(self):
        c = self.transition(ChangeKind.CANCEL_OWNER).state
        with self.assertRaises(LifecycleError):
            self.update(c,rev=3,starts_at=CONTENT.starts_at+H,ends_at=CONTENT.ends_at+H)

    def test_old_move_cannot_resurrect_cancel(self):
        o = self.op(2,ChangeKind.UPDATE,replace(CONTENT,staff="New"))
        a = self.apply(self.s,o).state
        c = self.transition(ChangeKind.CANCEL_OWNER,a,rev=3).state
        self.assertIs(self.apply(c,o).state.crm_status,BookingStatus.CANCELLED)
        self.assertIs(self.apply(c,replace(o, operation_id="old")).outcome,Outcome.STALE)

    def test_complete_keeps_calendar(self):
        r = self.transition(ChangeKind.COMPLETE,at=CONTENT.ends_at)
        self.assertIs(r.state.crm_status,BookingStatus.COMPLETED)
        self.assertEqual(str(self.parse(r.state)["STATUS"]),"CONFIRMED")
        self.assertEqual(r.state.event,self.s.event)
        self.assertFalse(r.needs_delivery)
        self.assertEqual(self.alarm_minutes(r.state),())

    def test_no_show_provisional_retains_history(self):
        r = self.transition(ChangeKind.NO_SHOW,at=CONTENT.starts_at)
        self.assertIs(r.state.crm_status,BookingStatus.NO_SHOW)
        self.assertEqual(str(self.parse(r.state)["STATUS"]),"CONFIRMED")
        self.assertFalse(r.needs_delivery)
        self.assertEqual(self.alarm_minutes(r.state),())

    def test_complete_before_start_rejected(self):
        with self.assertRaises(LifecycleError):
            self.transition(ChangeKind.COMPLETE)

    def test_no_show_before_start_rejected(self):
        with self.assertRaises(LifecycleError):
            self.transition(ChangeKind.NO_SHOW)

    def test_repeat_completed_new_id(self):
        a = self.transition(ChangeKind.COMPLETE,at=CONTENT.ends_at).state
        r = self.transition(ChangeKind.COMPLETE,a,rev=3,at=CONTENT.ends_at+M)
        self.assertIs(r.outcome,Outcome.NO_CHANGE)

    def test_no_show_after_complete_rejected(self):
        a = self.transition(ChangeKind.COMPLETE,at=CONTENT.ends_at).state
        with self.assertRaises(LifecycleError):
            self.transition(ChangeKind.NO_SHOW,a,rev=3,at=CONTENT.ends_at+M)

    def test_cancel_after_complete_rejected(self):
        a = self.transition(ChangeKind.COMPLETE,at=CONTENT.ends_at).state
        with self.assertRaises(LifecycleError):
            self.transition(ChangeKind.CANCEL_OWNER,a,rev=3,at=CONTENT.ends_at+M)

    def test_complete_after_cancel_rejected(self):
        a = self.transition(ChangeKind.CANCEL_OWNER).state
        with self.assertRaises(LifecycleError):
            self.transition(ChangeKind.COMPLETE,a,rev=3,at=CONTENT.ends_at)

    def test_crm_only_private_change(self):
        r = self.transition(ChangeKind.CRM_ONLY)
        self.assertEqual(r.state.event,self.s.event)
        self.assertFalse(r.needs_delivery)
        self.assertEqual(render_event(r.state,now=r.state.last_operation_at,namespace=DEMO_NAMESPACE),
                         render_event(self.s,now=r.state.last_operation_at,namespace=DEMO_NAMESPACE))

    def test_financial_dispute_does_not_change_completed_event(self):
        a = self.transition(ChangeKind.COMPLETE,at=CONTENT.ends_at).state
        r = self.transition(ChangeKind.CRM_ONLY,a,rev=3,at=CONTENT.ends_at+M)
        self.assertEqual(self.parse(r.state).decoded("DTSTART"),self.parse(a).decoded("DTSTART"))
        self.assertEqual(r.state.event.sequence,0)

    def test_late_confirmation_does_not_cancel(self):
        a = self.transition(ChangeKind.COMPLETE,at=CONTENT.ends_at).state
        for rev in range(3,6):
            a = self.transition(ChangeKind.CRM_ONLY,a,rev=rev,at=CONTENT.ends_at+rev*M).state
        self.assertIs(a.crm_status,BookingStatus.COMPLETED)
        self.assertEqual(a.event.sequence,0)

    def test_minimal_default(self):
        e = Calendar.from_ical(render_event(self.s,now=self.s.last_operation_at,
                                           namespace=DEMO_NAMESPACE)).walk("VEVENT")[0]
        self.assertEqual(str(e["SUMMARY"]),"Запись")
        self.assertFalse({"LOCATION","DESCRIPTION","URL"} & set(e.keys()))

    def test_no_private_fields_in_contract(self):
        with self.assertRaises(TypeError):
            replace(CONTENT, client_phone="synthetic-private")
        with self.assertRaises(TypeError):
            replace(self.creation, internal_comment="synthetic-private")

    def test_crm_only_no_payload(self):
        with self.assertRaises(LifecycleError):
            self.apply(self.s,self.op(2,ChangeKind.CRM_ONLY,CONTENT))

    def test_receipt_and_operation_id_not_exported(self):
        r = self.apply(None,replace(self.creation,operation_id="synthetic-operation-unique"))
        raw = render_event(r.state,now=r.state.last_operation_at,namespace=DEMO_NAMESPACE)
        self.assertNotIn(b"synthetic-operation-unique",raw)
        self.assertNotIn(r.state.receipts[0].fingerprint.encode(),raw)

    def test_cancel_reason_not_accepted(self):
        with self.assertRaises(TypeError):
            replace(self.creation, reason="synthetic-private")

    def test_invalid_secret_like_url_query(self):
        with self.assertRaises(CalendarValidationError):
            self.update(url="https://example.com/public?token=synthetic")

    def test_default_alarms(self): self.assertEqual(self.alarm_minutes(),(1440,120))

    def test_disable_alarms(self): self.assertEqual(self.alarm_minutes(self.update(reminders=()).state),())

    def test_three_reminders(self):
        r = self.update(reminders=(15,120,10080),starts_at=CONTENT.starts_at+timedelta(days=10),
                        ends_at=CONTENT.ends_at+timedelta(days=10))
        self.assertEqual(self.alarm_minutes(r.state),(10080,120,15))

    def test_reminder_change_increments_version(self):
        r = self.update(reminders=(60,))
        self.assertEqual(self.alarm_minutes(r.state),(60,))
        self.assertEqual(r.state.event.sequence,1)

    def test_move_earlier_three_hours(self):
        at = CREATED+H
        s = at+3*H
        r = self.update(at=at,starts_at=s,ends_at=s+H)
        self.assertEqual(self.alarm_minutes(r.state),(120,))

    def test_move_earlier_ninety_minutes(self):
        at = CREATED+H
        s = at+90*M
        r = self.update(at=at,starts_at=s,ends_at=s+H)
        self.assertEqual(self.alarm_minutes(r.state),())

    def test_move_later_restores_future_alarms(self):
        at = CREATED+H
        s = at+90*M
        a = self.update(at=at,starts_at=s,ends_at=s+H).state
        b = self.update(a,rev=3,at=at+M,starts_at=CONTENT.starts_at+timedelta(days=1),
                        ends_at=CONTENT.ends_at+timedelta(days=1)).state
        self.assertEqual(self.alarm_minutes(b),(1440,120))

    def test_exact_alarm_boundary_excluded(self):
        self.assertEqual(self.alarm_minutes(now=CONTENT.starts_at-24*H),(120,))
        self.assertEqual(self.alarm_minutes(now=CONTENT.starts_at-2*H),())

    def test_cancel_after_first_alarm(self):
        at = CONTENT.starts_at-4*H
        self.assertEqual(self.alarm_minutes(now=at),(120,))
        a = self.transition(ChangeKind.CANCEL_CLIENT,at=at).state
        self.assertEqual(self.alarm_minutes(a),())

    def test_export_later_does_not_increment_version(self):
        self.assertEqual(self.parse(now=CONTENT.starts_at-H).decoded("SEQUENCE"),0)

    def test_wrong_booking_rejected(self):
        with self.assertRaises(LifecycleError):
            self.apply(self.s,self.op(2,ChangeKind.UPDATE,booking=999))

    def test_wrong_organization_rejected(self):
        with self.assertRaises(LifecycleError):
            self.apply(self.s,self.op(2,ChangeKind.UPDATE,org=999))

    def test_wrong_namespace_rejected(self):
        other = UUID("37ec9c8a-cccb-4a98-be6b-d7e5666cf29b")
        with self.assertRaises(LifecycleError):
            self.apply(self.s,self.op(2,ChangeKind.UPDATE),namespace=other)

    def test_missing_creation_rejected(self):
        with self.assertRaises(RevisionGap):
            self.apply(None,self.op(2,ChangeKind.UPDATE))

    def test_initial_revision_not_one(self):
        with self.assertRaises(RevisionGap):
            self.apply(None,self.op(2))

    def test_create_again_rejected(self):
        with self.assertRaises(LifecycleError):
            self.apply(self.s,self.op(2))

    def test_invalid_kind_string(self):
        with self.assertRaises(LifecycleError):
            self.apply(self.s,replace(self.op(2),kind="update"))

    def test_invalid_operation_id(self):
        for bad in (""," ", "x"*129, "bad\nvalue"):
            with self.subTest(bad=bad),self.assertRaises(LifecycleError):
                self.apply(None,replace(self.creation,operation_id=bad))

    def test_invalid_source_revision(self):
        for bad in (0,-1,True,2**63):
            with self.subTest(bad=bad),self.assertRaises(LifecycleError):
                self.apply(None,replace(self.creation,source_revision=bad))

    def test_missing_update_payload(self):
        with self.assertRaises(LifecycleError):
            self.apply(self.s,self.op(2,ChangeKind.UPDATE,None))

    def test_invalid_duration(self):
        with self.assertRaises(CalendarValidationError): self.update(ends_at=CONTENT.starts_at)

    def test_invalid_timezone(self):
        with self.assertRaises(CalendarValidationError): self.update(timezone="Mars/Olympus")

    def test_timezone_change_not_allowed(self):
        with self.assertRaises(LifecycleError): self.update(timezone="UTC")

    def test_invalid_naive_time(self):
        with self.assertRaises(CalendarValidationError):
            self.update(starts_at=CONTENT.starts_at.replace(tzinfo=None))

    def test_invalid_subsecond_event_time(self):
        with self.assertRaises(CalendarValidationError):
            self.update(starts_at=CONTENT.starts_at.replace(microsecond=1))

    def test_invalid_subsecond_operation_time(self):
        with self.assertRaises(CalendarValidationError):
            self.update(at=CREATED.replace(microsecond=1))

    def test_future_operation_rejected(self):
        with self.assertRaises(LifecycleError):
            self.apply(self.s,self.op(2,ChangeKind.UPDATE),now=CREATED)

    def test_naive_now_rejected(self):
        with self.assertRaises(CalendarValidationError):
            self.apply(self.s,self.op(2,ChangeKind.UPDATE),now=CREATED.replace(tzinfo=None))

    def test_invalid_reminders(self):
        for bad in ((14,), (10081,), (120,120), (15,20,25,30), (True,), [120]):
            with self.subTest(bad=bad),self.assertRaises(CalendarValidationError): self.update(reminders=bad)

    def test_unsafe_control_character(self):
        with self.assertRaises(CalendarValidationError): self.update(description="bad\x00")

    def test_cross_midnight_rejected(self):
        with self.assertRaises(CalendarValidationError):
            self.update(starts_at=CONTENT.starts_at.replace(hour=23),ends_at=CONTENT.starts_at.replace(hour=0)+timedelta(days=1))

    def test_corrupt_state_uid_rejected(self):
        with self.assertRaises(LifecycleError):
            self.update(replace(self.s,uid="wrong"),staff="X")

    def test_corrupt_state_receipts_rejected(self):
        with self.assertRaises(LifecycleError):
            self.update(replace(self.s,receipts=()),staff="X")

    def test_input_state_not_mutated_on_failure(self):
        old=self.s
        with self.assertRaises(CalendarValidationError): self.update(ends_at=CONTENT.starts_at)
        self.assertEqual(old,self.s)
        self.assertEqual(len(self.s.receipts),1)

    def assert_zone_move(self,name):
        z=ZoneInfo(name)
        s=datetime(2027,1,15,14,tzinfo=z)
        c=replace(CONTENT,timezone=name,starts_at=s,ends_at=s+H)
        a=self.apply(None,self.op(content=c)).state
        b=self.apply(a,self.op(2,ChangeKind.UPDATE,replace(c,starts_at=s+timedelta(days=1),ends_at=s+timedelta(days=1)+H))).state
        self.assertEqual(self.parse(b).decoded("DTSTART"),(s+timedelta(days=1)).astimezone(UTC))
        self.assertEqual(b.uid,a.uid)
        self.assertEqual(b.event.sequence,1)

    def test_moscow(self): self.assert_zone_move("Europe/Moscow")
    def test_yekaterinburg(self): self.assert_zone_move("Asia/Yekaterinburg")
    def test_novosibirsk(self): self.assert_zone_move("Asia/Novosibirsk")
    def test_vladivostok(self): self.assert_zone_move("Asia/Vladivostok")
    def test_berlin(self): self.assert_zone_move("Europe/Berlin")
    def test_new_york(self): self.assert_zone_move("America/New_York")
    def test_utc(self): self.assert_zone_move("UTC")

    def test_dst_nonexistent_time(self):
        z=ZoneInfo("Europe/Berlin")
        c=replace(CONTENT,timezone=z.key,starts_at=datetime(2027,3,27,2,30,tzinfo=z),
                  ends_at=datetime(2027,3,27,3,30,tzinfo=z))
        a=self.apply(None,self.op(content=c)).state
        bad=replace(c,starts_at=datetime(2027,3,28,2,30,tzinfo=z),ends_at=datetime(2027,3,28,3,30,tzinfo=z))
        with self.assertRaises(CalendarValidationError): self.apply(a,self.op(2,ChangeKind.UPDATE,bad))

    def test_dst_ambiguous_fold_is_significant(self):
        z="Europe/Berlin"
        first=local_datetime(datetime(2027,10,31,2,15),z,fold=0)
        second=local_datetime(datetime(2027,10,31,2,15),z,fold=1)
        ends=local_datetime(datetime(2027,10,31,3,15),z)
        c=replace(CONTENT,timezone=z,starts_at=first,ends_at=ends)
        a=self.apply(None,self.op(content=c)).state
        b=self.apply(a,self.op(2,ChangeKind.UPDATE,replace(c,starts_at=second))).state
        self.assertEqual(b.event.starts_at-a.event.starts_at,H)
        self.assertEqual(b.event.sequence,1)

    def test_dst_ambiguous_naive_rejected(self):
        with self.assertRaises(CalendarValidationError):
            local_datetime(datetime(2027,10,31,2,15),"Europe/Berlin")

    def test_dst_spring_move_keeps_local_wall_time(self):
        z=ZoneInfo("America/New_York")
        start=datetime(2027,3,13,14,tzinfo=z)
        c=replace(CONTENT,timezone=z.key,starts_at=start,ends_at=start+H)
        a=self.apply(None,self.op(content=c)).state
        start2=datetime(2027,3,14,14,tzinfo=z)
        b=self.apply(a,self.op(2,ChangeKind.UPDATE,replace(c,starts_at=start2,ends_at=start2+H))).state
        self.assertEqual(b.event.starts_at-a.event.starts_at,23*H)

    def test_utc_date_boundary(self):
        z=ZoneInfo("Asia/Vladivostok")
        s=datetime(2027,1,16,1,tzinfo=z)
        c=replace(CONTENT,timezone=z.key,starts_at=s,ends_at=s+H)
        a=self.apply(None,self.op(content=c)).state
        self.assertEqual(self.parse(a).decoded("DTSTART").date().isoformat(),"2027-01-15")

    def test_leap_day_move(self):
        s=datetime(2028,2,29,14,tzinfo=ZoneInfo("Europe/Moscow"))
        a=self.update(starts_at=s,ends_at=s+H).state
        self.assertEqual(self.parse(a).decoded("DTSTART").date().isoformat(),"2028-02-29")

    def test_generated_examples_independent_parse(self):
        previous=None
        expected=["CONFIRMED","CONFIRMED","CANCELLED"]
        for i,(name,raw) in enumerate(example_files().items()):
            self.assertEqual(raw,(Path(__file__).parent/"examples"/name).read_bytes())
            self.assertTrue(raw.endswith(b"\r\n"))
            self.assertNotIn(b"\n",raw.replace(b"\r\n",b""))
            self.assertLessEqual(max(map(len,raw.split(b"\r\n"))),75)
            cal=Calendar.from_ical(raw)
            e=cal.walk("VEVENT")[0]
            self.assertNotIn("METHOD",cal)
            self.assertEqual(e.decoded("SEQUENCE"),i)
            self.assertEqual(str(e["STATUS"]),expected[i])
            self.assertEqual(len(e.walk("VALARM")),0 if i==2 else 2)
            if previous is not None:
                self.assertEqual(str(e["UID"]),str(previous["UID"]))
                self.assertEqual(e.decoded("CREATED"),previous.decoded("CREATED"))
                self.assertGreater(e.decoded("LAST-MODIFIED"),previous.decoded("LAST-MODIFIED"))
            previous=e

    def test_long_chain_and_retries(self):
        state=self.s
        for rev in range(2,52):
            op=self.op(rev,ChangeKind.UPDATE,replace(CONTENT,staff=f"Мастер {rev}"))
            r=self.apply(state,op)
            self.assertEqual(r.state.event.sequence,rev-1)
            self.assertEqual(r.state.uid,self.s.uid)
            retry=self.apply(r.state,op)
            self.assertFalse(retry.needs_delivery)
            self.assertEqual(retry.state,r.state)
            state=r.state
        self.assertEqual(len(state.receipts),51)
        self.assertEqual(self.apply(state,self.creation).state,state)

    def test_delivery_matches_exported_event_through_cancellation(self):
        moved = self.update(starts_at=CONTENT.starts_at + H, ends_at=CONTENT.ends_at + H)
        cancelled = self.apply(moved.state, self.op(3, ChangeKind.CANCEL_OWNER, None))
        for version, result in enumerate((self.result, moved, cancelled)):
            with self.subTest(version=version):
                raw = render_event(result.state, now=CANCELLED, namespace=DEMO_NAMESPACE)
                event = Calendar.from_ical(raw).walk("VEVENT")[0]
                self.assertEqual(result.delivery.uid, str(event["UID"]))
                self.assertEqual(result.delivery.uid, self.s.uid)
                self.assertEqual(result.delivery.sequence, int(event["SEQUENCE"]))
                self.assertEqual(result.delivery.sequence, version)
                self.assertEqual(result.delivery.idempotency_key, f"{self.s.uid}:{version}")
