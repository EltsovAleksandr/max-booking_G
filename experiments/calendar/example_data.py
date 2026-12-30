"""Synthetic examples only. Never reuse this namespace in production."""
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from .calendar_models import BookingEvent
from .ics_generator import generate_ics, generate_calendar

DEMO_NAMESPACE = UUID("9233bd91-96ad-4678-af74-018e658ee328")
NOW = datetime(2027, 1, 13, 10, tzinfo=timezone.utc)


def demo_event() -> BookingEvent:
    z = ZoneInfo("Europe/Moscow")
    return BookingEvent(
        organization_id=1, booking_id=1, summary="Стрижка — Студия №1",
        starts_at=datetime(2027, 1, 15, 14, tzinfo=z),
        ends_at=datetime(2027, 1, 15, 15, tzinfo=z), timezone=z.key,
        organization="Студия №1", staff="Александр", service="Мужская стрижка",
        address="Тверь, Тестовая улица, 10", url="https://example.com/booking/demo",
        created_at=datetime(2027, 1, 12, 11, tzinfo=timezone.utc),
        updated_at=datetime(2027, 1, 12, 12, tzinfo=timezone.utc))


def example_files() -> dict[str, bytes]:
    event = demo_event()
    en = replace(event, booking_id=2, summary="Haircut — Studio No. 1",
                 organization="Studio No. 1", staff="Alex", service="Haircut",
                 address="10 Test Street, Tver", description="Demo only")
    return {
        "booking_ru.ics": generate_ics(event, now=NOW, namespace=DEMO_NAMESPACE),
        "booking_en.ics": generate_ics(en, now=NOW, namespace=DEMO_NAMESPACE),
        "booking_minimal.ics": generate_ics(event, minimal=True, now=NOW, namespace=DEMO_NAMESPACE),
        "booking_multiple.ics": generate_calendar((event, en), now=NOW, namespace=DEMO_NAMESPACE),
    }


if __name__ == "__main__":
    dest = Path(__file__).parent / "examples"
    dest.mkdir(exist_ok=True)
    for name, data in example_files().items():
        (dest / name).write_bytes(data)
