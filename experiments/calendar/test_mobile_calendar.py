"""Mobile fixture contracts; no device, provider, network or real account."""
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
from itertools import product
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

from icalendar import Calendar

from .calendar_changes import ChangeKind
from .calendar_validation import CalendarValidationError, local_datetime
from .example_data import DEMO_NAMESPACE
from .ics_generator import make_uid, generate_ics
from .mobile_calendar import (Context, Evidence, Goal, Method, Platform, Provider,
                              _checked_route, confirmed_copy, connection_plan)
from .mobile_calendar_examples import (BASE_DATE, ZONES, change, content, create,
                                       example_files, short_reminder)
from .subscription_tokens import SecretLink, SubscriptionError, new_token, secret_link

UTC = timezone.utc
ROOT = Path(__file__).parent / "examples/mobile"
NOW = datetime(2026, 12, 29, 10, tzinfo=UTC)
COUNTS = (1, 5, 5, 1, 1, 1, 1, 3, 4, 1, 9, 1, 5, 0, 1)
NAMES = ("created", "rescheduled", "changed_service", "changed_staff", "cancelled")


def parse(raw: bytes) -> list:
    return Calendar.from_ical(raw).walk("VEVENT")


class MobileFilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.files = example_files(BASE_DATE)

    def test_exact_published_paths(self) -> None:
        self.assertEqual(len(self.files), 25)
        self.assertEqual({str(p.relative_to(ROOT)) for p in ROOT.rglob("*.ics")}, set(self.files))

    def test_bytes_match_generated(self) -> None:
        for path, body in self.files.items():
            with self.subTest(path=path):
                self.assertEqual((ROOT/path).read_bytes(), body)

    def test_each_independent_parser_and_wire_format(self) -> None:
        paths = sorted(ROOT.glob("*.ics"))
        for path, expected in zip(paths, COUNTS):
            with self.subTest(path=path.name):
                self.assertEqual(len(parse(path.read_bytes())), expected)
        for path in ROOT.rglob("*.ics"):
            with self.subTest(path=path.name):
                raw = path.read_bytes()
                calendar = Calendar.from_ical(raw)
                self.assertEqual(str(calendar["VERSION"]), "2.0")
                self.assertNotIn("METHOD", calendar)
                self.assertTrue(raw.endswith(b"END:VCALENDAR\r\n"))
                self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
                self.assertNotIn(b"\r", raw.replace(b"\r\n", b""))
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                for line in raw.split(b"\r\n"):
                    self.assertLessEqual(len(line), 75)
                    line.decode("utf-8", errors="strict")
                events = calendar.walk("VEVENT")
                self.assertEqual(len({str(e["UID"]) for e in events}), len(events))
                for event in events:
                    self.assertEqual(event.decoded("dtstamp"), event.decoded("last-modified"))
                    self.assertLessEqual(event.decoded("created"), event.decoded("dtstamp"))
                    self.assertLess(event.decoded("dtstart"), event.decoded("dtend"))
                    self.assertEqual(event.decoded("dtstart").utcoffset(), timedelta())
                    self.assertNotIn("ATTENDEE", event)
                    self.assertNotIn("ORGANIZER", event)
                    self.assertNotIn("URL", event)
                    self.assertNotIn("PRIVATE-", event.to_ical().decode())

    def test_no_private_fields_minimal(self) -> None:
        raw = (ROOT/"12_minimal_privacy.ics").read_bytes()
        e, = parse(raw)
        self.assertEqual(str(e["SUMMARY"]), "Запись")
        for key in ("LOCATION", "DESCRIPTION", "URL", "X-TIMEPOLIS-COLOR"):
            self.assertNotIn(key, e)
        self.assertNotIn(b"PRIVATE-", raw)
        self.assertFalse(e.walk("VALARM"))

    def test_lifecycle_and_snapshots(self) -> None:
        uid = make_uid(904, 1, namespace=DEMO_NAMESPACE)
        first_created = NOW-timedelta(hours=6)
        seen = []
        for i, name in enumerate(NAMES):
            with self.subTest(name=name):
                standalone, = parse((ROOT/f"lifecycle/{i+1:02d}_{name}.ics").read_bytes())
                feed = parse((ROOT/f"snapshots/{i+1:02d}_{name}.ics").read_bytes())
                self.assertEqual(len(feed), 5)
                self.assertEqual(str(standalone["UID"]), uid)
                found, = [e for e in feed if str(e["UID"]) == uid]
                for e in (standalone, found):
                    self.assertEqual(int(e["SEQUENCE"]), i)
                    self.assertEqual(e.decoded("created"), first_created)
                    self.assertEqual(e.decoded("dtstamp"), first_created+timedelta(hours=i))
                    self.assertEqual(e.decoded("last-modified"), first_created+timedelta(hours=i))
                    self.assertEqual(str(e["STATUS"]), "CANCELLED" if i==4 else "CONFIRMED")
                    self.assertEqual(len(e.walk("VALARM")), 0 if i==4 else 2)
                    self.assertEqual(e.decoded("dtstart"),
                        datetime(2027, 1, 2, 11, tzinfo=UTC) if i==0 else datetime(2027, 1, 3, 13, tzinfo=UTC))
                for key in ("UID","DTSTART","DTEND","SEQUENCE","STATUS","DTSTAMP","CREATED","LAST-MODIFIED"):
                    self.assertEqual(found[key], standalone[key])
                others = {str(e["UID"]): e.to_ical() for e in feed if str(e["UID"]) != uid}
                seen.append(others)
        self.assertTrue(all(x == seen[0] for x in seen))
        self.assertIn("Стрижка и укладка", str(parse((ROOT/"lifecycle/03_changed_service.ics").read_bytes())[0]["DESCRIPTION"]))
        self.assertIn("Мастер Е", str(parse((ROOT/"lifecycle/04_changed_staff.ics").read_bytes())[0]["DESCRIPTION"]))

    def test_completed_no_show_and_cancelled(self) -> None:
        for filename, status in (("05_booking_cancelled.ics", "CANCELLED"),
                                 ("06_booking_completed.ics", "CONFIRMED"),
                                 ("07_booking_no_show.ics", "CONFIRMED")):
            with self.subTest(filename=filename):
                e, = parse((ROOT/filename).read_bytes())
                self.assertEqual(str(e["STATUS"]), status)
                self.assertFalse(e.walk("VALARM"))
                if status == "CONFIRMED":
                    self.assertLess(e.decoded("dtstart"), NOW)

    def test_reminder_variants(self) -> None:
        events = parse((ROOT/"03_booking_with_reminders.ics").read_bytes())
        expected = [[], [15], [1440,120], [1440,120,15], [120]]
        for e, minutes in zip(events, expected):
            self.assertEqual([alarm.decoded("trigger") for alarm in e.walk("VALARM")],
                             [-timedelta(minutes=x) for x in minutes])

    def test_unicode_and_escaping(self) -> None:
        e, = parse((ROOT/"10_unicode_and_emoji.ics").read_bytes())
        self.assertEqual(str(e["SUMMARY"]), "Тренировка 🏂, запятая; точка")
        self.assertIn("Кириллица, emoji 🐈; обратная черта \\ и\nновая строка.", str(e["DESCRIPTION"]))
        raw = (ROOT/"15_long_description.ics").read_bytes()
        self.assertIn(b"\r\n ", raw)
        e, = parse(raw)
        self.assertIn(("Длинное описание, строка; 🏂 \\ " * 30)+"\nВторая строка.", str(e["DESCRIPTION"]))

    def test_color_and_staff_examples(self) -> None:
        e = parse((ROOT/"13_calendar_colors.ics").read_bytes())
        self.assertEqual({str(x["X-TIMEPOLIS-COLOR"]) for x in e}, {"#336699","#AA5533"})
        staff = parse((ROOT/"08_staff_calendar.ics").read_bytes())
        owner = parse((ROOT/"09_organization_calendar.ics").read_bytes())
        self.assertEqual({str(x["UID"]) for x in staff} - {str(x["UID"]) for x in owner}, set())
        block, = [x for x in staff if str(x["UID"]).startswith("block-")]
        self.assertEqual(str(block["SUMMARY"]), "Мастер А — перерыв")
        self.assertNotIn("DESCRIPTION", block)

    def test_empty(self) -> None:
        calendar = Calendar.from_ical((ROOT/"14_empty_calendar.ics").read_bytes())
        self.assertEqual(calendar.walk("VEVENT"), [])
        self.assertEqual(len(calendar.walk("VTIMEZONE")), 1)

    def test_future_and_reproducibility(self) -> None:
        self.assertEqual(example_files(BASE_DATE), self.files)
        later = example_files(BASE_DATE+timedelta(days=7))
        self.assertNotEqual(later, self.files)
        a, = parse(self.files["01_single_booking.ics"])
        b, = parse(later["01_single_booking.ics"])
        self.assertEqual(a["UID"], b["UID"])
        self.assertEqual(b.decoded("dtstart")-a.decoded("dtstart"), timedelta(days=7))
        for filename, raw in self.files.items():
            if filename.startswith(("06_", "07_", "14_")):
                continue
            for event in parse(raw):
                self.assertGreater(event.decoded("dtstart"), NOW)

    def test_short_reminder(self) -> None:
        body = short_reminder(NOW)
        e, = parse(body)
        self.assertEqual(e.decoded("dtstart"), NOW+timedelta(minutes=25))
        alarm, = e.walk("VALARM")
        self.assertEqual(alarm.decoded("trigger"), -timedelta(minutes=15))
        self.assertEqual(e.decoded("dtstart")+alarm.decoded("trigger"), NOW+timedelta(minutes=10))
        self.assertEqual(body, short_reminder(NOW))
        n, = parse(short_reminder(NOW+timedelta(seconds=1)))
        self.assertNotEqual(e["UID"], n["UID"])
        with self.assertRaises(CalendarValidationError):
            short_reminder(datetime(2026,12,29,20,30,tzinfo=UTC))


class MobileTimezoneTests(unittest.TestCase):
    def test_all_nine_zones_and_device_conversion(self) -> None:
        events = parse((ROOT/"11_different_timezones.ics").read_bytes())
        offsets = (3,2,5,7,10,9,1,-5,0)
        self.assertEqual(len(events), len(ZONES))
        for e, zone, offset in zip(events, ZONES, offsets):
            with self.subTest(zone=zone):
                hour = 0 if zone == "Asia/Vladivostok" else 14
                instant = datetime(2027,1,2,hour,tzinfo=UTC)-timedelta(hours=offset)
                self.assertEqual(e.decoded("dtstart"), instant)
                self.assertEqual(e.decoded("dtend"), instant+timedelta(hours=1))
                self.assertEqual(instant.astimezone(ZoneInfo(zone)).hour, hour)
                for device in ZONES:
                    self.assertEqual(instant.astimezone(ZoneInfo(device)).astimezone(UTC), instant)
        self.assertEqual(events[4].decoded("dtstart").date(), date(2027,1,1))

    def test_dst_gaps_and_folds(self) -> None:
        cases = (("Europe/Berlin", datetime(2027,3,28,2,30), datetime(2027,10,31,2,30)),
                 ("America/New_York", datetime(2027,3,14,2,30), datetime(2027,11,7,1,30)))
        for zone, gap, fold in cases:
            with self.subTest(zone=zone):
                for naive in (gap, fold):
                    with self.assertRaises(CalendarValidationError):
                        local_datetime(naive, zone)
                first = local_datetime(fold, zone, fold=0)
                second = local_datetime(fold, zone, fold=1)
                before = first.astimezone(UTC)
                after = second.astimezone(UTC)
                self.assertEqual(after-before, timedelta(hours=1))
                template = content(fold.date(), "DST", "Тест", "Мастер", zone=zone)
                state = create(replace(template, starts_at=first, ends_at=before+timedelta(minutes=15)), 90, NOW)
                moved = change(state, ChangeKind.UPDATE, NOW+timedelta(seconds=1),
                    replace(template, starts_at=second, ends_at=after+timedelta(minutes=15)))
                e, = parse(generate_ics(moved.event, now=NOW+timedelta(seconds=1), namespace=DEMO_NAMESPACE))
                self.assertEqual(moved.uid, state.uid)
                self.assertEqual(int(e["SEQUENCE"]), 1)
                self.assertEqual(e.decoded("dtstart"), after)

    def test_spring_transition_same_wall_time(self) -> None:
        for zone, before_day, after_day in (
            ("Europe/Berlin", date(2027,3,27), date(2027,3,28)),
            ("America/New_York", date(2027,3,13), date(2027,3,14)),
        ):
            with self.subTest(zone=zone):
                before = content(before_day, "DST", "Тест", "Мастер", zone=zone)
                after = content(after_day, "DST", "Тест", "Мастер", zone=zone)
                original = create(before, 88, NOW)
                moved = change(original, ChangeKind.UPDATE, NOW+timedelta(seconds=1), after)
                self.assertEqual(moved.uid, original.uid)
                self.assertEqual(moved.event.sequence, 1)
                self.assertEqual(moved.event.starts_at-original.event.starts_at, timedelta(hours=23))
                e, = parse(generate_ics(moved.event, now=NOW+timedelta(seconds=1), namespace=DEMO_NAMESPACE))
                self.assertEqual(e.decoded("dtstart"), after.starts_at.astimezone(UTC))
                self.assertEqual(e.decoded("dtstart").astimezone(ZoneInfo(zone)).hour, 14)

    def test_midnight_and_leap_day(self) -> None:
        c = content(date(2028,2,29), "Тест", "Тест", "Мастер", zone="Asia/Yakutsk")
        event = create(c, 80, NOW).event
        self.assertEqual(event.starts_at.astimezone(ZoneInfo(c.timezone)).date(), date(2028,2,29))
        with self.assertRaises(CalendarValidationError):
            create(replace(c, ends_at=c.starts_at+timedelta(hours=10)),81,NOW)


class MobilePlanTests(unittest.TestCase):
    def test_all_context_combinations(self) -> None:
        for platform, context, provider, goal in product(Platform, Context, Provider, Goal):
            with self.subTest(platform=platform, context=context, provider=provider, goal=goal):
                plan = connection_plan(platform, context, provider, goal)
                methods = {c.method for c in plan.choices}
                self.assertTrue(plan.needs_user_action)
                self.assertIn("секретна", plan.warning)
                self.assertEqual(len(methods), len(plan.choices))
                self.assertIn(Method.MANUAL, methods)
                self.assertIn(Method.NATIVE, methods)
                self.assertFalse(next(c for c in plan.choices if c.method is Method.NATIVE).available)
                self.assertNotIn("://", repr(plan))
                if goal is Goal.SINGLE:
                    self.assertIn(Method.DOWNLOAD, methods)
                    self.assertIn(Method.OPEN, methods)
                    self.assertNotIn(Method.HTTPS, methods)
                else:
                    self.assertIn(Method.COPY, methods)
                    self.assertIn(Method.HTTPS, methods)
                    self.assertFalse(next(c for c in plan.choices if c.method is Method.WEBCAL).available)

    def test_unknown_not_guaranteed(self) -> None:
        plan = connection_plan(Platform.UNKNOWN, Context.UNKNOWN, Provider.UNKNOWN, Goal.SUBSCRIBE)
        self.assertTrue(all(x.evidence is not Evidence.DOCUMENTED for x in plan.choices))
        with self.assertRaises(FrozenInstanceError):
            plan.needs_user_action = False  # type: ignore[misc]

    def test_provider_specific(self) -> None:
        for platform in (Platform.IPHONE, Platform.IPAD, Platform.MACOS):
            p = connection_plan(platform, Context.BROWSER, Provider.APPLE, Goal.SUBSCRIBE)
            self.assertIn("подпис", p.choices[1].instruction)
            self.assertEqual(p.choices[1].evidence, Evidence.DOCUMENTED)
        p = connection_plan(Platform.ANDROID, Context.MAX, Provider.GOOGLE, Goal.SUBSCRIBE)
        self.assertIn("компьютере", p.choices[1].instruction)
        self.assertEqual(p.choices[1].evidence, Evidence.TRY)
        self.assertIn("downloadFile", connection_plan(Platform.ANDROID, Context.MAX,
                     Provider.SAMSUNG, Goal.SINGLE).choices[0].instruction)

    def test_invalid_context(self) -> None:
        for bad in (False, None, "iphone", ["unknown"]):
            with self.assertRaisesRegex(SubscriptionError, "^Invalid calendar connection context$"):
                connection_plan(bad, Context.UNKNOWN, Provider.UNKNOWN, Goal.SINGLE)  # type: ignore[arg-type]

    def test_secret_diagnostics_and_confirmation(self) -> None:
        token = new_token(lambda n: bytes(range(n)))
        base = "https://calendar.example.invalid/subscriptions"
        link = secret_link(base, token)
        self.assertEqual(_checked_route(link, trusted_base_url=base, user_confirmed=True), link)
        self.assertNotIn(token, repr(link))
        self.assertNotIn(token, repr(_checked_route(link, trusted_base_url=base, user_confirmed=True)))
        for bad, origin, confirm in (
            (link, base, False), (link, base, 1),
            (SecretLink(token, link.url.replace("https:", "http:")), base, True),
            (SecretLink(token, link.url.replace("https:", "webcal:")), base, True),
            (SecretLink(token, link.url+"?secret="+token), base, True),
            (SecretLink(token, link.url.replace("calendar.example.invalid", "different.example.invalid")), base, True),
            (link, "http://calendar.example.invalid", True),
            (SecretLink(token, link.url+"#fragment"), base, True),
            (SecretLink("BAD-"+token, link.url), base, True),
        ):
            with self.subTest(confirmation=type(confirm).__name__):
                with self.assertRaises(SubscriptionError) as raised:
                    _checked_route(bad, trusted_base_url=origin, user_confirmed=confirm)  # type: ignore[arg-type]
                self.assertNotIn(token, str(raised.exception))
                self.assertNotIn(link.url, str(raised.exception))
                self.assertTrue(raised.exception.__suppress_context__ or raised.exception.__context__ is None)


class MobileCopyTests(unittest.TestCase):
    def setUp(self):
        from .subscription_test_support import fixture
        self.repo, self.clock, self.manager, _ = fixture()
        self.issued = self.manager.create(1, name="Test", request_id="one")

    def copy(self, issued, profile=1, confirmed=True, sid=None):
        from .subscription_test_support import BASE_URL
        return confirmed_copy(issued.link, trusted_base_url=BASE_URL, user_confirmed=confirmed,
                              repository=self.repo, authenticated_profile_id=profile,
                              subscription_id=issued.subscription.id if sid is None else sid)

    def test_owner_and_explicit_action(self):
        self.assertEqual(self.copy(self.issued), self.issued.link)
        self.assertIsNone(self.manager.list(1)[0].last_used_at)
        for kwargs in (dict(profile=2), dict(profile=True), dict(confirmed=False),
                       dict(confirmed=1), dict(sid=2)):
            with self.assertRaises(SubscriptionError):
                self.copy(self.issued, **kwargs)

    def test_rotation_and_pause(self):
        from .calendar_subscriptions import SubscriptionStatus
        new = self.manager.rotate(1, self.issued.subscription.id, expected_revision=1)
        with self.assertRaises(SubscriptionError):
            self.copy(self.issued)
        self.assertEqual(self.copy(new), new.link)
        self.manager.set_status(1, new.subscription.id, expected_revision=2,
                                status=SubscriptionStatus.DISABLED)
        with self.assertRaises(SubscriptionError):
            self.copy(new)

    def test_bulk_revoke_and_deletion(self):
        self.manager.revoke_all(1, request_id="all")
        with self.assertRaises(SubscriptionError):
            self.copy(self.issued)
        other = self.manager.create(1, name="New", request_id="new")
        self.repo.delete_profile(1, now=self.clock.now)
        with self.assertRaises(SubscriptionError):
            self.copy(other)

    def test_membership_loss(self):
        from .test_calendar_access import AccessTests
        from .calendar_scopes import ScopeKind
        f = AccessTests()
        f.setUp()
        self.repo = f.repo
        issued = f.issue(f.scope(ScopeKind.STAFF_SELF, 2))
        self.assertEqual(self.copy(issued), issued.link)
        f.member_update(2, active=False)
        f.member_update(2, active=True)
        with self.assertRaises(SubscriptionError):
            self.copy(issued)
