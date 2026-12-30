"""Generate synthetic, deterministic mobile test files; no secret links."""
from argparse import ArgumentParser
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .calendar_changes import CalendarContent, CalendarState, ChangeKind, Operation
from .calendar_feed import render_feed
from .calendar_lifecycle import apply_operation, render_event
from .calendar_scopes import BlockKind, BlockPresentation, TimeBlock
from .calendar_subscriptions import Detail, SubscriptionSettings
from .calendar_validation import local_datetime, utc_datetime
from .example_data import DEMO_NAMESPACE
from .ics_generator import generate_calendar, generate_ics
from .subscription_repository import DisplayField, EventGrant, FeedEntry

UTC = timezone.utc
MOSCOW = ZoneInfo("Europe/Moscow")
BASE_DATE = date(2026, 12, 29)
ZONES = ("Europe/Moscow", "Europe/Kaliningrad", "Asia/Yekaterinburg",
         "Asia/Novosibirsk", "Asia/Vladivostok", "Asia/Yakutsk",
         "Europe/Berlin", "America/New_York", "UTC")
SETTINGS = SubscriptionSettings(timezone=MOSCOW.key, detail=Detail.SELECTED,
    show_organization=True, show_service=True, show_staff=True,
    show_address=True, show_description=True)
FIELDS = frozenset({DisplayField.ORGANIZATION, DisplayField.SERVICE,
                    DisplayField.STAFF, DisplayField.ADDRESS,
                    DisplayField.DESCRIPTION, DisplayField.REMINDERS})


def content(day: date, service: str, org: str, staff: str,
            *, zone: str = MOSCOW.key, hour: int = 14,
            reminders: tuple[int, ...] = (1440, 120)) -> CalendarContent:
    start = local_datetime(datetime.combine(day, time(hour)), zone)
    return CalendarContent(summary=service, starts_at=start,
        ends_at=start + timedelta(hours=1), timezone=zone, organization=org,
        staff=staff, service=service, address="Вымышленный адрес, учебный стенд",
        description="Синтетическое событие; не является реальной записью.",
        reminders=reminders)


def create(c: CalendarContent, booking: int, now: datetime, *, organization: int = 904) -> CalendarState:
    return apply_operation(None, Operation(organization_id=organization, booking_id=booking,
        operation_id="demo-1", source_revision=1, occurred_at=now,
        kind=ChangeKind.CREATE, content=c), now=now, namespace=DEMO_NAMESPACE).state


def change(state: CalendarState, kind: ChangeKind, now: datetime,
           c: CalendarContent | None = None) -> CalendarState:
    revision = state.source_revision + 1
    return apply_operation(state, Operation(organization_id=state.event.organization_id,
        booking_id=state.event.booking_id, operation_id=f"demo-{revision}",
        source_revision=revision, occurred_at=now, kind=kind, content=c),
        now=now, namespace=DEMO_NAMESPACE).state


def snapshot(states: tuple[CalendarState, ...], now: datetime, *,
             settings: SubscriptionSettings = SETTINGS,
             blocks: tuple[BlockPresentation, ...] = (),
             colors: tuple[str, ...] = ()) -> bytes:
    # These are explicitly authorized synthetic projections, not a bypass for
    # actual roles or a new access path. The real feed still checks live grants.
    entries = tuple(FeedEntry(state=s, grant=EventGrant(fields=FIELDS),
        staff_color=colors[i % len(colors)] if colors else None,
        organization_color="#4477AA" if colors else None)
        for i, s in enumerate(states))
    return render_feed(entries, settings, now=now, namespace=DEMO_NAMESPACE, blocks=blocks)


def example_files(base: date) -> dict[str, bytes]:
    now = datetime.combine(base, time(10), UTC)
    created = now - timedelta(hours=6)
    day = base + timedelta(days=4)
    haircut = content(day, "Стрижка ✂", "Барбершоп «Учебный»", "Мастер А")
    salon = content(day + timedelta(days=1), "Маникюр", "Салон «Макет»", "Мастер Б")
    auto = content(day + timedelta(days=2), "Диагностика авто", "Автосервис «Пример»", "Мастер В")
    tutor = content(day + timedelta(days=3), "Математика", "Репетитор «Тест»", "Учитель Г")
    sports = content(day + timedelta(days=4), "Тренировка 🏂", "Спортзал «Демо»", "Тренер Д")
    states = tuple(create(c, i, created, organization=903+i) for i, c in enumerate((haircut, salon, auto, tutor, sports), 1))
    first = states[0]
    moved_c = replace(haircut, starts_at=haircut.starts_at+timedelta(days=1, hours=2),
                      ends_at=haircut.ends_at+timedelta(days=1, hours=2))
    moved = change(first, ChangeKind.UPDATE, created+timedelta(hours=1), moved_c)
    service_c = replace(moved_c, summary="Стрижка и укладка", service="Стрижка и укладка")
    service = change(moved, ChangeKind.UPDATE, created+timedelta(hours=2), service_c)
    staff = change(service, ChangeKind.UPDATE, created+timedelta(hours=3),
                   replace(service_c, staff="Мастер Е"))
    cancelled = change(staff, ChangeKind.CANCEL_CLIENT, created+timedelta(hours=4))
    old_day = base-timedelta(days=2)
    completed = change(create(content(old_day, "Завершённое занятие", "Репетитор «Тест»",
                    "Учитель Г"), 16, created-timedelta(days=4)), ChangeKind.COMPLETE, now)
    missed = change(create(content(old_day, "Пропущенное занятие", "Спортзал «Демо»",
                    "Тренер Д"), 17, created-timedelta(days=4)), ChangeKind.NO_SHOW, now)
    unicode = create(replace(sports, summary="Тренировка 🏂, запятая; точка",
                    description="Кириллица, emoji 🐈; обратная черта \\ и\nновая строка."), 18, created)
    long = create(replace(tutor, description=("Длинное описание, строка; 🏂 \\ " * 30)
                        + "\nВторая строка."), 19, created)
    zoned = tuple(create(content(day, f"Часовой пояс {z}", "Учебный стенд", "Мастер Т",
                    zone=z, hour=0 if z == "Asia/Vladivostok" else 14), 30+i, created)
                  for i, z in enumerate(ZONES))
    block = BlockPresentation(block=TimeBlock(id=1, subject_id=1, kind=BlockKind.BREAK,
        organization_id=904, starts_at=datetime.combine(day, time(12), MOSCOW),
        ends_at=datetime.combine(day, time(12, 30), MOSCOW),
        created_at=created, updated_at=created), staff_name="Мастер А", describe_kind=True)
    staff_second = salon_for_staff(states[1], first)
    organization_second = create(content(day + timedelta(days=1), "Бритьё",
        "Барбершоп «Учебный»", "Мастер Б"), 21, created)
    reminders = tuple(create(replace(haircut, summary=f"Напоминания {i}", reminders=r),
                        50+i, created) for i, r in enumerate(((), (15,), (1440,120), (1440,120,15))))
    near = create(replace(haircut, summary="Прошедшее первое напоминание",
        starts_at=now+timedelta(hours=3), ends_at=now+timedelta(hours=4)), 60, created)
    hidden = create(replace(haircut, summary="PRIVATE-SUMMARY", staff="PRIVATE-STAFF",
        address="PRIVATE-ADDRESS", description="PRIVATE-NOTE",
        url="https://example.invalid/PRIVATE-PATH"), 61, created)
    def single(s: CalendarState) -> bytes:
        return render_event(s, now=now, namespace=DEMO_NAMESPACE, minimal=False)
    files = {
        "01_single_booking.ics": single(first),
        "02_multiple_bookings.ics": generate_calendar(tuple(s.event for s in states), now=now, namespace=DEMO_NAMESPACE),
        "03_booking_with_reminders.ics": generate_calendar(tuple(s.event for s in (*reminders, near)), now=now, namespace=DEMO_NAMESPACE),
        "04_booking_rescheduled.ics": single(moved),
        "05_booking_cancelled.ics": single(cancelled),
        "06_booking_completed.ics": snapshot((completed,), now),
        "07_booking_no_show.ics": snapshot((missed,), now),
        "08_staff_calendar.ics": snapshot((first, staff_second), now, blocks=(block,)),
        "09_organization_calendar.ics": snapshot((first, staff_second, organization_second), now, blocks=(block,)),
        "10_unicode_and_emoji.ics": single(unicode),
        "11_different_timezones.ics": generate_calendar(tuple(s.event for s in zoned), now=now, namespace=DEMO_NAMESPACE),
        "12_minimal_privacy.ics": snapshot((hidden,), now, settings=SubscriptionSettings(timezone=MOSCOW.key, show_reminders=False)),
        "13_calendar_colors.ics": snapshot(states, now, colors=("#336699","#AA5533")),
        "14_empty_calendar.ics": snapshot((), now),
        "15_long_description.ics": single(long),
    }
    for i, (name, state) in enumerate(zip(("created", "rescheduled", "changed_service",
                                          "changed_staff", "cancelled"),
                                         (first, moved, service, staff, cancelled)), 1):
        files[f"lifecycle/{i:02d}_{name}.ics"] = single(state)
        files[f"snapshots/{i:02d}_{name}.ics"] = snapshot((state, *states[1:]), now)
    return files


def salon_for_staff(state: CalendarState, first: CalendarState) -> CalendarState:
    # Separate synthetic booking whose approved master matches the first.
    c = content(state.event.starts_at.astimezone(MOSCOW).date(), "Укладка",
                "Барбершоп «Учебный»", first.event.staff or "Мастер А")
    return create(c, 20, first.event.created_at)


def short_reminder(now: datetime) -> bytes:
    now = utc_datetime(now, precise=True)
    c = content(now.astimezone(MOSCOW).date(), "Учебное напоминание", "Тест", "Мастер Т")
    c = replace(c, starts_at=now+timedelta(minutes=25),
                ends_at=now+timedelta(minutes=35), reminders=(15,))
    # Validation rejects Moscow-midnight crossing rather than bypassing policy.
    return generate_ics(create(c, 10_000_000_000 + int(now.timestamp()), now).event, now=now, namespace=DEMO_NAMESPACE)


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--base-date", type=date.fromisoformat, default=BASE_DATE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--short-reminder", action="store_true")
    args = parser.parse_args()
    files = ({"short_reminder.ics": short_reminder(datetime.now(UTC).replace(microsecond=0))}
             if args.short_reminder else example_files(args.base_date))
    for name, body in files.items():
        dest = args.output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
    print(f"Generated {len(files)} synthetic ICS files")


if __name__ == "__main__":
    main()
