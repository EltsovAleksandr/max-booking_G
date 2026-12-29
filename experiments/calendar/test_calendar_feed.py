import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from icalendar import Calendar

from .calendar_changes import BookingStatus, ChangeKind, Outcome
from .calendar_feed import render_feed
from .calendar_subscriptions import Detail, SubscriptionStatus
from .calendar_validation import CalendarValidationError, local_datetime
from .subscription_repository import DisplayField, EventGrant, FeedEntry
from .subscription_test_support import (CONTENT, FULL, GRANT, NAMESPACE, NOW,
                                        SETTINGS, booking, change, fixture)
from .subscription_tokens import SubscriptionError


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.repo, self.clock, self.manager, self.feed = fixture()
        self.issued = self.manager.create(1, name="Тест", settings=FULL, request_id="create")
        self.token = self.issued.link.token
        self.sub = self.issued.subscription

    def configure(self, settings):
        self.sub = self.manager.configure(1, self.sub.id, expected_revision=self.sub.revision,
                                          settings=settings)

    def response(self, tag=None):
        return self.feed.get(self.token, if_none_match=tag)

    def events(self, response=None):
        data = self.response() if response is None else response
        self.assertEqual(data.status, 200)
        return Calendar.from_ical(data.body).walk("VEVENT")

    def event(self):
        events = self.events()
        self.assertEqual(len(events), 1)
        return events[0]

    def tag(self):
        return dict(self.response().headers)["ETag"]

    def assert_no(self, text):
        self.assertNotIn(text, self.response().body.decode())

    def test_empty_valid(self):
        parsed = Calendar.from_ical(self.response().body)
        self.assertEqual(parsed["VERSION"], "2.0")
        self.assertEqual(parsed.walk("VEVENT"), [])
        self.assertEqual(len(parsed.walk("VTIMEZONE")), 1)

    def test_empty_has_stable_etag(self):
        tag = self.tag()
        self.clock.now += timedelta(seconds=1)
        self.assertEqual(self.tag(), tag)

    def test_one_event_independent_parser(self):
        created = booking(self.repo)
        e = self.event()
        self.assertEqual(str(e["UID"]), created.state.uid)
        self.assertEqual(e.decoded("dtstart"), CONTENT.starts_at)
        self.assertEqual(e.decoded("dtend"), CONTENT.ends_at)
        self.assertEqual(int(e["SEQUENCE"]), 0)

    def test_multiple_events_sorted(self):
        booking(self.repo, booking_id=2, content=replace(CONTENT,
                starts_at=CONTENT.starts_at+timedelta(days=1),
                ends_at=CONTENT.ends_at+timedelta(days=1)))
        booking(self.repo, booking_id=1)
        events = self.events()
        self.assertEqual(len(events), 2)
        self.assertLess(events[0].decoded("dtstart"), events[1].decoded("dtstart"))

    def test_tie_break_determinism(self):
        booking(self.repo, booking_id=3)
        booking(self.repo, booking_id=2)
        with self.repo.transaction() as tx:
            entries = tx.events_for(1)
        a = render_feed(entries, FULL, now=NOW, namespace=NAMESPACE)
        b = render_feed(reversed(entries), FULL, now=NOW, namespace=NAMESPACE)
        self.assertEqual(a, b)

    def test_duplicate_same_snapshot_deduplicated(self):
        booking(self.repo)
        with self.repo.transaction() as tx:
            entries = tx.events_for(1)
        body = render_feed(entries*2, FULL, now=NOW, namespace=NAMESPACE)
        self.assertEqual(len(Calendar.from_ical(body).walk("VEVENT")), 1)

    def test_duplicate_conflicting_grants_rejected(self):
        state = booking(self.repo).state
        with self.assertRaises(SubscriptionError):
            render_feed((FeedEntry(state, GRANT), FeedEntry(state, EventGrant())),
                        FULL, now=NOW, namespace=NAMESPACE)

    def test_duplicate_conflicting_versions_rejected_even_outside_window(self):
        state = booking(self.repo).state
        new = change(self.repo, content=replace(CONTENT, description="another")).state
        with self.assertRaises(SubscriptionError):
            render_feed((FeedEntry(state, GRANT), FeedEntry(new, GRANT)),
                        replace(FULL, future_days=0), now=NOW, namespace=NAMESPACE)

    def test_wrong_uid_rejected(self):
        state = booking(self.repo).state
        with self.assertRaises(SubscriptionError):
            render_feed((FeedEntry(replace(state, uid="wrong"), GRANT),), FULL,
                        now=NOW, namespace=NAMESPACE)

    def test_org_collision_isolated(self):
        booking(self.repo, org=1)
        booking(self.repo, org=2)
        self.assertEqual(len({str(e["UID"]) for e in self.events()}), 2)

    def test_other_profile_events_absent(self):
        booking(self.repo, profile=2)
        self.assertEqual(self.events(), [])

    def test_profile_sees_multiple_organizations_only_granted(self):
        booking(self.repo, org=1)
        booking(self.repo, org=2)
        booking(self.repo, org=3, profile=2)
        self.assertEqual(len(self.events()), 2)
        self.repo.grant(1, 1, 1, None)
        self.assertEqual(len(self.events()), 1)

    def test_minimal(self):
        booking(self.repo)
        self.configure(SETTINGS)
        e = self.event()
        self.assertEqual(str(e["SUMMARY"]), "Запись")
        self.assertNotIn("DESCRIPTION", e)
        self.assertNotIn("LOCATION", e)
        self.assertEqual(e.walk("VALARM"), [])

    def test_full_approved_fields(self):
        booking(self.repo)
        e = self.event()
        desc = str(e["DESCRIPTION"])
        for value in (CONTENT.organization, CONTENT.service, CONTENT.staff,
                      CONTENT.description, "1234.56 RUB", "TEST-PHONE"):
            self.assertIn(value, desc)
        self.assertEqual(str(e["LOCATION"]), CONTENT.address)

    def test_summary_and_url_not_passed_through(self):
        booking(self.repo)
        self.assertEqual(str(self.event()["SUMMARY"]), CONTENT.service)
        self.assert_no("PRIVATE-SUMMARY")
        self.assert_no("PRIVATE-PATH")
        self.assertNotIn("URL", self.event())

    def test_token_not_in_body_or_headers(self):
        booking(self.repo)
        response = self.response()
        self.assertNotIn(self.token.encode(), response.body)
        self.assertNotIn(self.token, repr(response))
        self.assertNotIn(self.issued.link.url, repr(response))

    def test_no_unapproved_fields_even_full_settings(self):
        booking(self.repo, grant=EventGrant())
        e = self.event()
        self.assertEqual(str(e["SUMMARY"]), "Запись")
        self.assertNotIn("DESCRIPTION", e)
        self.assertNotIn("LOCATION", e)

    def test_price_setting_off(self):
        booking(self.repo)
        self.configure(replace(FULL, show_price=False))
        self.assert_no("1234.56")

    def test_price_permission_off(self):
        booking(self.repo, grant=replace(GRANT, fields=GRANT.fields-{DisplayField.PRICE}))
        self.assert_no("1234.56")

    def test_phone_setting_off(self):
        booking(self.repo)
        self.configure(replace(FULL, show_phone=False))
        self.assert_no("TEST-PHONE")

    def test_phone_not_master(self):
        booking(self.repo, grant=replace(GRANT, is_master=False))
        self.assert_no("TEST-PHONE")

    def test_phone_permission_off(self):
        booking(self.repo, grant=replace(GRANT, phone_permission=False))
        self.assert_no("TEST-PHONE")

    def test_phone_field_grant_off(self):
        booking(self.repo, grant=replace(GRANT, fields=GRANT.fields-{DisplayField.PHONE}))
        self.assert_no("TEST-PHONE")

    def test_organization_setting_off(self):
        booking(self.repo)
        self.configure(replace(FULL, show_organization=False))
        self.assert_no(CONTENT.organization)

    def test_service_setting_off(self):
        booking(self.repo)
        self.configure(replace(FULL, show_service=False))
        self.assert_no(CONTENT.service)

    def test_staff_setting_off(self):
        booking(self.repo)
        self.configure(replace(FULL, show_staff=False))
        self.assert_no(CONTENT.staff)

    def test_address_setting_off(self):
        booking(self.repo)
        self.configure(replace(FULL, show_address=False))
        self.assertNotIn("LOCATION", self.event())

    def test_description_setting_off(self):
        booking(self.repo)
        self.configure(replace(FULL, show_description=False))
        self.assert_no("Строка")

    def test_settings_minimal_wins(self):
        booking(self.repo)
        self.configure(replace(FULL, detail=Detail.MINIMAL))
        self.assert_no("TEST-PHONE")
        self.assert_no("1234.56")

    def test_live_phone_revocation_changes_etag(self):
        booking(self.repo)
        tag = self.tag()
        self.repo.grant(1, 1, 1, replace(GRANT, phone_permission=False))
        new = self.response(tag)
        self.assertEqual(new.status, 200)
        self.assertNotIn(b"TEST-PHONE", new.body)
        self.assertNotEqual(dict(new.headers)["ETag"], tag)

    def test_live_grant_revocation_changes_etag(self):
        booking(self.repo)
        tag = self.tag()
        self.repo.grant(1, 1, 1, None)
        revised = self.response(tag)
        self.assertEqual(revised.status, 200)
        self.assertEqual(self.events(revised), [])

    def test_permission_restore_reflects_current_event(self):
        booking(self.repo)
        self.repo.grant(1, 1, 1, None)
        change(self.repo, content=replace(CONTENT, service="Новая услуга"))
        self.repo.grant(1, 1, 1, GRANT)
        self.assertEqual(str(self.event()["SUMMARY"]), "Новая услуга")

    def test_device_settings_independent(self):
        booking(self.repo)
        other = self.manager.create(1, name="minimal", settings=SETTINGS, request_id="device2")
        first = self.response()
        second = self.feed.get(other.link.token)
        self.assertIn(b"TEST-PHONE", first.body)
        self.assertNotIn(b"TEST-PHONE", second.body)
        self.assertEqual(str(self.events(first)[0]["UID"]), str(self.events(second)[0]["UID"]))

    def test_content_type_and_private_cache(self):
        response = self.response()
        self.assertEqual(dict(response.headers)["Content-Type"], "text/calendar; charset=utf-8")
        self.assertIn("no-store", dict(response.headers)["Cache-Control"])
        self.assertIn("private", dict(response.headers)["Cache-Control"])

    def test_etag_is_hash_of_bytes(self):
        from hashlib import sha256
        response = self.response()
        self.assertEqual(dict(response.headers)["ETag"], '"' + sha256(response.body).hexdigest() + '"')

    def test_etag_304(self):
        tag = self.tag()
        response = self.response(tag)
        self.assertEqual((response.status, response.body), (304, b""))
        self.assertEqual(dict(response.headers)["ETag"], tag)

    def test_etag_weak_match(self):
        self.assertEqual(self.response("W/" + self.tag()).status, 304)

    def test_etag_list(self):
        self.assertEqual(self.response('"unrelated,tag", W/' + self.tag()).status, 304)

    def test_etag_wildcard(self):
        self.assertEqual(self.response("*").status, 304)

    def test_etag_malformed_miss(self):
        self.assertEqual(self.response(self.tag() + ", bad").status, 200)

    def test_unknown_token_identical_error(self):
        from .subscription_tokens import new_token
        self.assertEqual(self.feed.get(new_token(), if_none_match="*"),
                         self.feed.get("INVALID", if_none_match="*"))
        self.assertEqual(self.feed.get("INVALID").status, 404)

    def test_revoked_never_304(self):
        tag = self.tag()
        self.manager.set_status(1, self.sub.id, expected_revision=1, status=SubscriptionStatus.REVOKED)
        for value in (tag, "*"):
            self.assertEqual(self.response(value).status, 404)
            self.assertNotIn("ETag", dict(self.response(value).headers))

    def test_disabled_never_304(self):
        tag = self.tag()
        self.manager.set_status(1, self.sub.id, expected_revision=1, status=SubscriptionStatus.DISABLED)
        self.assertEqual(self.response(tag).status, 404)

    def test_rotated_old_never_304(self):
        tag = self.tag()
        replacement = self.manager.rotate(1, self.sub.id, expected_revision=1)
        self.assertEqual(self.response(tag).status, 404)
        self.assertEqual(self.feed.get(replacement.link.token).status, 200)

    def test_deleted_profile_never_304(self):
        tag = self.tag()
        self.repo.delete_profile(1, now=NOW)
        self.assertEqual(self.response(tag).status, 404)

    def test_etag_stable_as_time_passes_without_changes(self):
        booking(self.repo)
        tag = self.tag()
        self.clock.now += timedelta(seconds=1)
        self.assertEqual(self.response(tag).status, 304)

    def test_etag_alarm_crosses_boundary(self):
        booking(self.repo)
        tag = self.tag()
        self.clock.now = CONTENT.starts_at - timedelta(hours=24)
        e = self.events(self.response(tag))[0]
        self.assertEqual(len(e.walk("VALARM")), 1)
        self.assertNotEqual(self.tag(), tag)

    def test_etag_changes_settings(self):
        booking(self.repo)
        tag = self.tag()
        self.configure(replace(FULL, show_address=False))
        self.assertEqual(self.response(tag).status, 200)

    def test_etag_rename_no_body_change(self):
        tag = self.tag()
        self.manager.configure(1, self.sub.id, expected_revision=1, name="Ноутбук")
        self.assertEqual(self.response(tag).status, 304)

    def test_etag_changes_new_booking(self):
        tag = self.tag()
        booking(self.repo)
        self.assertEqual(self.response(tag).status, 200)

    def test_past_future_window_inclusive(self):
        self.configure(replace(FULL, past_days=1, future_days=1))
        for i, days in enumerate((-2, -1, 0, 1, 2), 1):
            start = NOW+timedelta(days=days)
            booking(self.repo, booking_id=i, content=replace(CONTENT, starts_at=start,
                    ends_at=start+timedelta(hours=1)), now=NOW-timedelta(days=5))
        self.assertEqual([e.decoded("dtstart") for e in self.events()],
                         [NOW+timedelta(days=d) for d in (-1,0,1)])

    def test_etag_window_passes(self):
        self.configure(replace(FULL, future_days=2))
        booking(self.repo)
        tag = self.tag()
        self.assertEqual(self.events(), [])
        self.clock.now += timedelta(days=1)
        self.assertEqual(len(self.events(self.response(tag))), 1)

    def test_empty_first_booking_window_expiry_and_304(self):
        self.configure(replace(FULL, past_days=0, future_days=3))
        empty = self.response()
        empty_tag = dict(empty.headers)["ETag"]
        self.assertEqual(self.events(empty), [])
        booking(self.repo)
        populated = self.response(empty_tag)
        self.assertEqual(len(self.events(populated)), 1)
        populated_tag = dict(populated.headers)["ETag"]
        self.assertNotEqual(empty_tag, populated_tag)
        self.clock.now = CONTENT.ends_at + timedelta(days=1)
        expired = self.response(populated_tag)
        self.assertEqual(self.events(expired), [])
        expired_tag = dict(expired.headers)["ETag"]
        self.assertNotEqual(populated_tag, expired_tag)
        final = self.response(expired_tag)
        self.assertEqual((final.status, final.body), (304, b""))

    def test_move_preserves_uid_increments_sequence_and_stamps(self):
        booking(self.repo)
        prior = self.event()
        self.clock.now += timedelta(minutes=1)
        content = replace(CONTENT, starts_at=CONTENT.starts_at+timedelta(days=1),
                          ends_at=CONTENT.ends_at+timedelta(days=1))
        change(self.repo, content=content, now=self.clock.now)
        e = self.event()
        self.assertEqual(e["UID"], prior["UID"])
        self.assertEqual(e["SEQUENCE"], 1)
        self.assertEqual(e.decoded("dtstart"), content.starts_at)
        self.assertEqual(e.decoded("created"), prior.decoded("created"))
        self.assertEqual(e.decoded("dtstamp"), self.clock.now)

    def test_duration_change(self):
        booking(self.repo)
        content = replace(CONTENT, ends_at=CONTENT.ends_at+timedelta(minutes=30))
        change(self.repo, content=content)
        self.assertEqual(self.event().decoded("dtend"), content.ends_at)

    def test_service_and_staff_change(self):
        booking(self.repo)
        change(self.repo, content=replace(CONTENT, service="Новая", staff="Другой"))
        e = self.event()
        self.assertEqual(str(e["SUMMARY"]), "Новая")
        self.assertIn("Другой", str(e["DESCRIPTION"]))

    def test_cancel_keeps_uid_without_alarms(self):
        state = booking(self.repo).state
        change(self.repo, kind=ChangeKind.CANCEL_OWNER)
        e = self.event()
        self.assertEqual(str(e["UID"]), state.uid)
        self.assertEqual(e["STATUS"], "CANCELLED")
        self.assertEqual(e["SEQUENCE"], 1)
        self.assertEqual(e.walk("VALARM"), [])
        self.assertNotIn("METHOD", Calendar.from_ical(self.response().body))

    def test_stale_move_does_not_resurrect_cancel(self):
        booking(self.repo)
        content = replace(CONTENT, starts_at=CONTENT.starts_at+timedelta(days=1),
                          ends_at=CONTENT.ends_at+timedelta(days=1))
        change(self.repo, content=content)
        change(self.repo, revision=3, kind=ChangeKind.CANCEL_CLIENT)
        tag = self.tag()
        result = change(self.repo, content=content)
        self.assertEqual(result.outcome, Outcome.DUPLICATE)
        self.assertEqual(self.response(tag).status, 304)
        self.assertEqual(self.event()["STATUS"], "CANCELLED")

    def test_completed_visit_retained(self):
        booking(self.repo)
        self.clock.now = CONTENT.ends_at
        change(self.repo, kind=ChangeKind.COMPLETE, now=self.clock.now)
        self.assertEqual(self.event()["STATUS"], "CONFIRMED")
        self.assertEqual(self.event().walk("VALARM"), [])

    def test_no_show_retained_no_alarms(self):
        booking(self.repo)
        self.clock.now = CONTENT.starts_at
        change(self.repo, kind=ChangeKind.NO_SHOW, now=self.clock.now)
        e = self.event()
        self.assertEqual(e["STATUS"], "CONFIRMED")
        self.assertEqual(e.walk("VALARM"), [])

    def test_crm_only_does_not_change_feed(self):
        booking(self.repo)
        tag = self.tag()
        change(self.repo, kind=ChangeKind.CRM_ONLY)
        self.assertEqual(self.response(tag).status, 304)

    def test_reminder_setting_and_permission(self):
        booking(self.repo)
        self.assertEqual(len(self.event().walk("VALARM")), 2)
        self.configure(replace(FULL, show_reminders=False))
        self.assertEqual(self.event().walk("VALARM"), [])
        self.configure(FULL)
        self.repo.grant(1, 1, 1, replace(GRANT, fields=GRANT.fields-{DisplayField.REMINDERS}))
        self.assertEqual(self.event().walk("VALARM"), [])

    def test_reminder_intervals_update(self):
        booking(self.repo)
        change(self.repo, content=replace(CONTENT, reminders=(15, 60, 120)))
        # CHANGE-040/044: CRM intervals do not override the personal subscription.
        self.assertEqual(len(self.event().walk("VALARM")), 2)
        self.configure(replace(FULL, reminder_minutes=(15, 60, 120)))
        self.assertEqual(len(self.event().walk("VALARM")), 3)

    def test_move_reminders_recalculated(self):
        booking(self.repo)
        start = NOW + timedelta(minutes=90)
        change(self.repo, content=replace(CONTENT, starts_at=start,
                                         ends_at=start+timedelta(hours=1)))
        self.assertEqual(self.event().walk("VALARM"), [])

    def test_timezone_metadata_no_instant_change(self):
        booking(self.repo)
        before = self.event().decoded("dtstart")
        self.configure(replace(FULL, timezone="Asia/Vladivostok"))
        parsed = Calendar.from_ical(self.response().body)
        self.assertEqual(parsed["X-WR-TIMEZONE"], "Asia/Vladivostok")
        self.assertEqual(self.event().decoded("dtstart"), before)

    def test_timezone_window_uses_display_date(self):
        self.configure(replace(FULL, past_days=0, future_days=0))
        start = datetime(2027,1,10,22,tzinfo=timezone.utc)
        booking(self.repo, content=replace(CONTENT, starts_at=start, ends_at=start+timedelta(minutes=30)))
        self.assertEqual(len(self.events()), 1)
        self.configure(replace(FULL, past_days=0, future_days=0, timezone="Europe/Moscow"))
        self.assertEqual(self.events(), [])

    def test_dst_fold_two_distinct_instants(self):
        self.clock.now = datetime(2027,10,30,10,tzinfo=timezone.utc)
        local = datetime(2027,10,31,2,15)
        for i, fold in enumerate((0,1),1):
            start = local_datetime(local, "Europe/Berlin", fold=fold)
            end = local_datetime(datetime(2027,10,31,2,45), "Europe/Berlin", fold=fold)
            booking(self.repo, booking_id=i, now=self.clock.now,
                    content=replace(CONTENT, starts_at=start, ends_at=end, timezone="Europe/Berlin"))
        a,b = [e.decoded("dtstart") for e in self.events()]
        self.assertEqual(b-a, timedelta(hours=1))

    def test_dst_spring_nonexistent_rejected(self):
        with self.assertRaises(CalendarValidationError):
            local_datetime(datetime(2027,3,28,2,30), "Europe/Berlin")

    def test_dst_spring_move_across_offset(self):
        self.clock.now = datetime(2027,3,26,10,tzinfo=timezone.utc)
        start = local_datetime(datetime(2027,3,27,10), "Europe/Berlin")
        end = local_datetime(datetime(2027,3,27,11), "Europe/Berlin")
        content = replace(CONTENT, starts_at=start, ends_at=end, timezone="Europe/Berlin")
        booking(self.repo, content=content, now=self.clock.now)
        old = self.event().decoded("dtstart")
        new = local_datetime(datetime(2027,3,28,10), "Europe/Berlin")
        new_end = local_datetime(datetime(2027,3,28,11), "Europe/Berlin")
        change(self.repo, content=replace(content, starts_at=new, ends_at=new_end), now=self.clock.now)
        self.assertEqual(self.event().decoded("dtstart")-old, timedelta(hours=23))

    def test_unicode_folding_and_escaping(self):
        booking(self.repo)
        body = self.response().body
        self.assertTrue(all(len(line)<=75 for line in body.split(b"\r\n")))
        self.assertNotIn(b"\n", body.replace(b"\r\n",b""))
        self.assertIn(CONTENT.description, str(self.event()["DESCRIPTION"]))

    def test_injection_is_text_not_property(self):
        booking(self.repo, content=replace(CONTENT, description="a\r\nATTENDEE:foo"))
        e = self.event()
        self.assertNotIn("ATTENDEE",e)
        self.assertIn("ATTENDEE:foo",str(e["DESCRIPTION"]))

    def test_inputs_unchanged(self):
        result = booking(self.repo)
        old = result.state
        self.response()
        with self.repo.transaction() as tx:
            self.assertEqual(tx.events_for(1)[0].state, old)
        self.assertEqual(old.event.description, CONTENT.description)

    def test_cancelled_event_outside_period_not_included(self):
        booking(self.repo)
        change(self.repo, kind=ChangeKind.CANCEL_CLIENT)
        self.configure(replace(FULL, future_days=1))
        self.assertEqual(self.events(), [])

    def test_no_financial_or_internal_crm_fields(self):
        from dataclasses import fields
        from .calendar_changes import CalendarContent
        names = {f.name for f in fields(CalendarContent)}
        self.assertFalse({"phone", "internal_comment", "dispute", "token", "session_id"} & names)


if __name__ == "__main__":
    unittest.main()
