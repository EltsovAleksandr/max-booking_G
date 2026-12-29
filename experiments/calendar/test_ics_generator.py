"""Independent parsing by icalendar; no application imports or live services."""
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase, main
from uuid import UUID
from zoneinfo import ZoneInfo

from icalendar import Calendar

from . import (BookingEvent, EventStatus, CalendarValidationError, generate_ics,
               generate_calendar, make_uid, local_datetime)
from .example_data import demo_event, DEMO_NAMESPACE, NOW, example_files

UTC = timezone.utc


class TestICS(TestCase):
    def setUp(self):
        self.event = demo_event()
        self.options = {"now": NOW, "namespace": DEMO_NAMESPACE}

    def data(self, event=None, **options):
        return generate_ics(self.event if event is None else event, **(self.options | options))

    def parsed(self, event=None, **options):
        return Calendar.from_ical(self.data(event, **options))

    def vevent(self, event=None, **options):
        return self.parsed(event, **options).walk("VEVENT")[0]

    def bad(self, **kwargs):
        with self.assertRaises(CalendarValidationError):
            self.data(replace(self.event, **kwargs))

    def test_normal(self):
        e = self.vevent()
        self.assertEqual(str(e["SUMMARY"]), "Стрижка — Студия №1")
        self.assertEqual(e.decoded("DTSTART"), datetime(2027, 1, 15, 11, tzinfo=UTC))
        self.assertEqual(e.decoded("DTEND"), datetime(2027, 1, 15, 12, tzinfo=UTC))
        self.assertEqual(str(e["LOCATION"]), self.event.address)
        self.assertEqual(str(e["URL"]), self.event.url)
        self.assertIn("Александр", str(e["DESCRIPTION"]))

    def test_optional_none(self):
        e = self.vevent(replace(self.event, organization=None, staff=None, service=None,
                               address=None, description=None, url=None))
        self.assertFalse({"LOCATION", "DESCRIPTION", "URL"} & set(e.keys()))

    def test_optional_blank(self):
        e = self.vevent(replace(self.event, organization="", staff=" ", service="",
                               address="", description=" "))
        self.assertNotIn("DESCRIPTION", e)
        self.assertNotIn("LOCATION", e)

    def test_multiple(self):
        data = generate_calendar([self.event, replace(self.event, booking_id=2)], **self.options)
        e = Calendar.from_ical(data).walk("VEVENT")
        self.assertEqual(len(e), 2)
        self.assertNotEqual(e[0]["UID"], e[1]["UID"])

    def test_empty_calendar(self):
        with self.assertRaises(CalendarValidationError):
            generate_calendar([], **self.options)

    def test_repeat_bytes(self):
        self.assertEqual(self.data(), self.data())

    def test_uid_stable_after_now_changes(self):
        e = self.vevent(now=self.event.starts_at - timedelta(hours=3))
        self.assertEqual(e["UID"], self.vevent()["UID"])

    def test_uid_different_organization(self):
        self.assertNotEqual(self.vevent()["UID"], self.vevent(replace(self.event, organization_id=2))["UID"])

    def test_uid_different_bookings(self):
        self.assertNotEqual(make_uid(1, 1, namespace=DEMO_NAMESPACE), make_uid(1, 2, namespace=DEMO_NAMESPACE))

    def test_uid_namespace_isolation(self):
        alt = UUID("37ec9c8a-cccb-4a98-be6b-d7e5666cf29b")
        self.assertNotEqual(self.vevent()["UID"], self.vevent(namespace=alt)["UID"])

    def test_uid_no_plain_identifiers(self):
        uid = str(self.vevent()["UID"])
        self.assertRegex(uid, r"^[a-f0-9]{64}$")
        self.assertNotIn("@", uid)

    def test_uid_move(self):
        moved = replace(self.event, starts_at=self.event.starts_at+timedelta(hours=1),
                        ends_at=self.event.ends_at+timedelta(hours=1), sequence=1)
        e = self.vevent(moved)
        self.assertEqual(e["UID"], self.vevent()["UID"])
        self.assertNotEqual(e["DTSTART"], self.vevent()["DTSTART"])
        self.assertEqual(e.decoded("SEQUENCE"), 1)

    def test_uid_service_change(self):
        self.assertEqual(self.vevent(replace(self.event, service="Мойка"))["UID"], self.vevent()["UID"])

    def test_uid_staff_change(self):
        self.assertEqual(self.vevent(replace(self.event, staff="Мастер 2"))["UID"], self.vevent()["UID"])

    def test_duplicate_uid(self):
        with self.assertRaises(CalendarValidationError):
            generate_calendar((self.event, self.event), **self.options)

    def test_conflicting_uid_versions(self):
        with self.assertRaises(CalendarValidationError):
            generate_calendar((self.event, replace(self.event, sequence=1)), **self.options)

    def test_invalid_id_zero(self): self.bad(organization_id=0)
    def test_invalid_id_negative(self): self.bad(booking_id=-1)
    def test_invalid_id_bool(self): self.bad(organization_id=True)
    def test_invalid_id_overflow(self): self.bad(booking_id=2**63)
    def test_invalid_namespace(self):
        with self.assertRaises(CalendarValidationError):
            self.data(namespace=UUID(int=0))

    def test_zero_duration(self): self.bad(ends_at=self.event.starts_at)
    def test_negative_duration(self): self.bad(ends_at=self.event.starts_at-timedelta(minutes=1))
    def test_end_before_start_with_different_offsets(self):
        self.bad(ends_at=datetime(2027,1,15,13,tzinfo=ZoneInfo("Asia/Yekaterinburg")))
    def test_naive_start(self): self.bad(starts_at=self.event.starts_at.replace(tzinfo=None))
    def test_naive_end(self): self.bad(ends_at=self.event.ends_at.replace(tzinfo=None))
    def test_naive_now(self):
        with self.assertRaises(CalendarValidationError):
            self.data(now=NOW.replace(tzinfo=None))
    def test_invalid_zone(self): self.bad(timezone="Mars/Olympus")
    def test_abbreviation_zone(self): self.bad(timezone="CET")
    def test_missing_zone(self): self.bad(timezone="")
    def test_fixed_offset_as_zone(self): self.bad(timezone="+03:00")
    def test_fractional_event_time(self): self.bad(starts_at=self.event.starts_at.replace(microsecond=1))

    def zone_case(self, name, expected_hour):
        z = ZoneInfo(name)
        event = replace(self.event, timezone=name, starts_at=datetime(2027,1,15,14,tzinfo=z),
                        ends_at=datetime(2027,1,15,15,tzinfo=z))
        self.assertEqual(self.vevent(event).decoded("DTSTART"), datetime(2027,1,15,expected_hour,tzinfo=UTC))

    def test_zone_moscow(self): self.zone_case("Europe/Moscow", 11)
    def test_zone_yekaterinburg(self): self.zone_case("Asia/Yekaterinburg", 9)
    def test_zone_novosibirsk(self): self.zone_case("Asia/Novosibirsk", 7)
    def test_zone_vladivostok(self): self.zone_case("Asia/Vladivostok", 4)
    def test_zone_berlin(self): self.zone_case("Europe/Berlin", 13)
    def test_zone_new_york(self): self.zone_case("America/New_York", 19)
    def test_zone_utc(self): self.zone_case("UTC", 14)

    def test_organization_midnight_not_utc(self):
        start = datetime(2027,1,15,20,30,tzinfo=UTC)
        self.bad(starts_at=start, ends_at=start+timedelta(hours=1))

    def test_end_exactly_midnight_rejected(self):
        self.bad(starts_at=datetime(2027,1,15,20,tzinfo=UTC), ends_at=datetime(2027,1,15,21,tzinfo=UTC))

    def test_utc_date_change_same_local_date(self):
        start = datetime(2027,1,15,23,30,tzinfo=UTC)
        e = replace(self.event, starts_at=start, ends_at=start+timedelta(hours=1))
        self.assertEqual(self.vevent(e).decoded("DTEND").day, 16)

    def test_spring_gap_rejected_berlin(self):
        with self.assertRaises(CalendarValidationError):
            local_datetime(datetime(2027,3,28,2,30), "Europe/Berlin")

    def test_spring_gap_rejected_new_york_both_folds(self):
        for fold in (0,1):
            with self.subTest(fold=fold), self.assertRaises(CalendarValidationError):
                self.data(replace(self.event, timezone="America/New_York",
                                  starts_at=datetime(2027,3,14,2,30,tzinfo=ZoneInfo("America/New_York"),fold=fold),
                                  ends_at=datetime(2027,3,14,4,tzinfo=ZoneInfo("America/New_York"))))

    def test_ambiguous_requires_fold(self):
        with self.assertRaises(CalendarValidationError):
            local_datetime(datetime(2027,10,31,2,30), "Europe/Berlin")

    def test_ambiguous_two_instants(self):
        a = local_datetime(datetime(2027,10,31,2,30), "Europe/Berlin", fold=0)
        b = local_datetime(datetime(2027,10,31,2,30), "Europe/Berlin", fold=1)
        self.assertEqual(b.astimezone(UTC)-a.astimezone(UTC), timedelta(hours=1))

    def test_fall_back_positive_actual_duration(self):
        z = ZoneInfo("America/New_York")
        e = replace(self.event, timezone=z.key, starts_at=datetime(2027,11,7,1,45,tzinfo=z,fold=0),
                    ends_at=datetime(2027,11,7,1,15,tzinfo=z,fold=1))
        p = self.vevent(e)
        self.assertEqual(p.decoded("DTEND") - p.decoded("DTSTART"), timedelta(minutes=30))

    def test_spring_transition_actual_duration(self):
        z = ZoneInfo("Europe/Berlin")
        e = replace(self.event, timezone=z.key, starts_at=datetime(2027,3,28,1,30,tzinfo=z),
                    ends_at=datetime(2027,3,28,3,30,tzinfo=z))
        p = self.vevent(e)
        self.assertEqual(p.decoded("DTEND") - p.decoded("DTSTART"), timedelta(hours=1))

    def test_fold_invalid_ordinary_time(self):
        with self.assertRaises(CalendarValidationError):
            local_datetime(datetime(2027,1,15,14), "Europe/Moscow", fold=1)

    def test_local_datetime_naive_required(self):
        with self.assertRaises(CalendarValidationError):
            local_datetime(self.event.starts_at, "Europe/Moscow")

    def test_client_zone_preserves_instant(self):
        p = self.vevent()
        self.assertEqual(p.decoded("DTSTART").astimezone(ZoneInfo("America/New_York")).hour, 6)

    def test_leap_year(self):
        start = datetime(2028,2,29,14,tzinfo=UTC)
        self.assertEqual(self.vevent(replace(self.event, starts_at=start, ends_at=start+timedelta(hours=1))).decoded("DTSTART").day,29)

    def test_cyrillic(self): self.assertEqual(str(self.vevent()["SUMMARY"]), self.event.summary)
    def test_emoji(self):
        title = "⛄🏂 студия"
        self.assertEqual(str(self.vevent(replace(self.event, summary=title))["SUMMARY"]), title)

    def test_long_utf8_lines(self):
        title = "a"*71 + "😀й"*100
        payload = self.data(replace(self.event, summary=title))
        for line in payload.split(b"\r\n"):
            self.assertLessEqual(len(line),75)
            line.decode("utf-8")
        self.assertEqual(str(Calendar.from_ical(payload).walk("VEVENT")[0]["SUMMARY"]),title)
        self.assertIn(b"\r\n ",payload)

    def test_long_ascii(self):
        value = "A" * 900
        self.assertEqual(str(self.vevent(replace(self.event, summary=value))["SUMMARY"]),value)

    def test_special_characters(self):
        value = "Тест, часть; Путь\\файл\nСтрока"
        e = self.vevent(replace(self.event, summary=value))
        self.assertEqual(str(e["SUMMARY"]),value)
        self.assertIn(b"\\,", self.data(replace(self.event,summary=value)))
        self.assertIn(b"\\;", self.data(replace(self.event,summary=value)))

    def test_crlf_only(self):
        payload = self.data()
        self.assertTrue(payload.endswith(b"\r\n"))
        self.assertNotIn(b"\n",payload.replace(b"\r\n",b""))
        self.assertNotIn(b"\r",payload.replace(b"\r\n",b""))
        self.assertFalse(payload.startswith(b"\xef\xbb\xbf"))

    def test_line_injection(self):
        value = "first\r\nATTENDEE:mailto:example@example.com\rEND:VEVENT"
        e = self.vevent(replace(self.event, summary=value, description=value))
        self.assertNotIn("ATTENDEE",e)
        self.assertEqual(str(e["SUMMARY"]),value.replace("\r\n","\n").replace("\r","\n"))
        self.assertEqual(len(self.parsed(replace(self.event, summary=value)).walk("VEVENT")),1)

    def test_control_rejected(self): self.bad(summary="bad\x00")
    def test_surrogate_rejected(self): self.bad(description="\ud800")
    def test_empty_summary(self): self.bad(summary=" \t\n")
    def test_nonstring_text(self): self.bad(summary=123)
    def test_default_alarms(self):
        alarms = self.vevent().walk("VALARM")
        self.assertEqual([a.decoded("TRIGGER") for a in alarms], [timedelta(days=-1),timedelta(hours=-2)])
        self.assertTrue(all(a["ACTION"] == "DISPLAY" and a.get("DESCRIPTION") for a in alarms))

    def test_three_hours(self):
        alarms = self.vevent(now=self.event.starts_at-timedelta(hours=3)).walk("VALARM")
        self.assertEqual([a.decoded("TRIGGER") for a in alarms], [timedelta(hours=-2)])

    def test_one_hour_thirty(self):
        self.assertFalse(self.vevent(now=self.event.starts_at-timedelta(minutes=90)).walk("VALARM"))

    def test_exact_trigger_now(self):
        self.assertFalse(self.vevent(now=self.event.starts_at-timedelta(hours=2)).walk("VALARM"))

    def test_past_booking(self):
        self.assertFalse(self.vevent(now=self.event.ends_at).walk("VALARM"))

    def test_off(self):
        self.assertFalse(self.vevent(replace(self.event, reminders=())).walk("VALARM"))

    def test_reminder_duplicates(self): self.bad(reminders=(120,120))
    def test_reminder_minimum(self):
        a = self.vevent(replace(self.event, reminders=(15,))).walk("VALARM")[0]
        self.assertEqual(a.decoded("TRIGGER"),timedelta(minutes=-15))
    def test_reminder_maximum(self):
        now = self.event.starts_at-timedelta(days=8)
        e = replace(self.event, reminders=(10080,),created_at=now,updated_at=now)
        self.assertEqual(self.vevent(e,now=now).walk("VALARM")[0].decoded("TRIGGER"),timedelta(days=-7))
    def test_reminder_three(self):
        self.assertEqual(len(self.vevent(replace(self.event,reminders=(15,60,120))).walk("VALARM")),3)
    def test_reminder_four(self): self.bad(reminders=(15,60,120,1440))
    def test_reminder_under(self): self.bad(reminders=(14,))
    def test_reminder_over(self): self.bad(reminders=(10081,))
    def test_reminder_negative(self): self.bad(reminders=(-15,))
    def test_reminder_float(self): self.bad(reminders=(15.0,))
    def test_reminder_mutable_list(self): self.bad(reminders=[15])
    def test_reminder_bool(self): self.bad(reminders=(True,))
    def test_url_http(self): self.bad(url="http://example.com")
    def test_url_script(self): self.bad(url="javascript:alert(1)")
    def test_url_credentials(self): self.bad(url="https://user:pass@example.com/")
    def test_url_query(self): self.bad(url="https://example.com/?token=abc")
    def test_url_fragment(self): self.bad(url="https://example.com/#secret")
    def test_url_injection(self): self.bad(url="https://example.com/\r\nATTENDEE:mailto:bad")
    def test_url_encoded_injection(self): self.bad(url="https://example.com/%0d%0a")
    def test_url_bad_percent(self): self.bad(url="https://example.com/%xx")
    def test_url_invalid_port(self): self.bad(url="https://example.com:99999/")
    def test_url_local(self): self.bad(url="https://127.0.0.1/")
    def test_url_invalid_authority(self): self.bad(url="https://[2606:4700:4700::1111]example.com/")
    def test_url_invalid_path(self): self.bad(url="https://example.com/[bad]")
    def test_url_missing_host(self): self.bad(url="https:///path")
    def test_url_encoded_utf8(self):
        uri="https://example.com/%D1%82%D0%B5%D1%81%D1%82"
        self.assertEqual(str(self.vevent(replace(self.event,url=uri))["URL"]),uri)

    def test_negative_sequence(self): self.bad(sequence=-1)
    def test_overflow_sequence(self): self.bad(sequence=2**31)
    def test_bool_sequence(self): self.bad(sequence=True)
    def test_max_sequence(self):
        self.assertEqual(self.vevent(replace(self.event,sequence=2**31-1)).decoded("SEQUENCE"),2**31-1)
    def test_invalid_status(self): self.bad(status="COMPLETED")
    def test_tentative(self): self.assertEqual(self.vevent(replace(self.event,status=EventStatus.TENTATIVE))["STATUS"],"TENTATIVE")
    def test_cancelled(self):
        e=self.vevent(replace(self.event,status=EventStatus.CANCELLED,sequence=1))
        self.assertEqual(e["STATUS"],"CANCELLED")
        self.assertEqual(e["UID"],self.vevent()["UID"])
        self.assertFalse(e.walk("VALARM"))
    def test_timestamp_order(self): self.bad(created_at=self.event.updated_at+timedelta(seconds=1))
    def test_timestamp_future(self): self.bad(updated_at=NOW+timedelta(seconds=1))
    def test_timestamp_fields(self):
        e=self.vevent()
        self.assertEqual(e.decoded("CREATED"),self.event.created_at)
        self.assertEqual(e.decoded("LAST-MODIFIED"),self.event.updated_at)
        self.assertEqual(e.decoded("DTSTAMP"),self.event.updated_at)

    def test_timestamp_fractional_documented(self):
        t=self.event.updated_at.replace(microsecond=999999)
        self.assertEqual(self.vevent(replace(self.event,updated_at=t)).decoded("DTSTAMP"),self.event.updated_at)

    def test_required_properties(self):
        c=self.parsed()
        self.assertEqual(str(c["VERSION"]),"2.0")
        self.assertIn("PRODID",c)
        self.assertNotIn("METHOD",c)
        e=c.walk("VEVENT")[0]
        self.assertTrue({"UID","DTSTAMP","DTSTART","DTEND","SUMMARY","STATUS","SEQUENCE"} <= set(e.keys()))
        self.assertNotIn("TZID", e["DTSTART"].params)
        self.assertFalse(c.walk("VTIMEZONE"))

    def test_minimal_privacy(self):
        p=self.data(minimal=True)
        e=Calendar.from_ical(p).walk("VEVENT")[0]
        self.assertEqual(str(e["SUMMARY"]),"Запись")
        self.assertFalse({"LOCATION","DESCRIPTION","URL","ATTENDEE","ORGANIZER"} & set(e.keys()))
        self.assertNotIn("Александр".encode(),p)
        self.assertNotIn("Студия".encode(),p)
        self.assertNotIn(b"example.com",p)

    def test_allowlist_model(self):
        self.assertEqual({f.name for f in fields(BookingEvent)},
                         {"organization_id","booking_id","summary","starts_at","ends_at","timezone","created_at",
                          "updated_at","organization","staff","service","address","description","url","status","sequence","reminders","color"})
    def test_reject_arbitrary_database_object(self):
        with self.assertRaises(CalendarValidationError):
            self.data({"client_phone":"+70000000000","token":"secret"})
    def test_read_file_samples(self):
        for name, expected in example_files().items():
            with self.subTest(name=name):
                raw=(Path(__file__).parent/"examples"/name).read_bytes()
                self.assertEqual(raw,expected)
                parsed=Calendar.from_ical(raw)
                self.assertEqual(len(parsed.walk("VEVENT")),2 if name=="booking_multiple.ics" else 1)
                for e in parsed.walk("VEVENT"):
                    self.assertLess(e.decoded("DTSTART"),e.decoded("DTEND"))

if __name__=="__main__":
    main()
