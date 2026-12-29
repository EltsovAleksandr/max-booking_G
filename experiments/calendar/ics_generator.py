"""RFC 5545 serialization; pure, no clock/network/database access."""
from collections.abc import Iterable
from datetime import datetime, timedelta
from uuid import UUID
import hashlib
import hmac
import struct

from .calendar_models import BookingEvent, EventStatus
from .calendar_validation import (CalendarValidationError, utc_datetime,
                                  validate_event, validate_identity)


def make_uid(organization_id: int, booking_id: int, *, namespace: UUID) -> str:
    """Opaque stable UID. Persist a private per-deployment namespace outside ICS."""
    validate_identity(organization_id, booking_id, namespace)
    data = b"timepolis-booking-ics-v1\0" + struct.pack(">QQ", organization_id, booking_id)
    return hmac.new(namespace.bytes, data, hashlib.sha256).hexdigest()


def _text(value: str) -> str:
    return (value.replace("\r\n", "\n").replace("\r", "\n")
            .replace("\\", "\\\\").replace("\n", "\\n")
            .replace(";", "\\;").replace(",", "\\,"))


def _date(value: datetime) -> str:
    d = utc_datetime(value)
    return f"{d.year:04d}{d.month:02d}{d.day:02d}T{d.hour:02d}{d.minute:02d}{d.second:02d}Z"


def _fold(line: str) -> bytes:
    # Each physical line is <=75 octets, including the continuation space.
    segments: list[bytes] = []
    part = bytearray()
    for char in line:
        octets = char.encode("utf-8")
        if len(part) + len(octets) > 75:
            segments.append(bytes(part))
            part = bytearray(b" ")
        part.extend(octets)
    segments.append(bytes(part))
    return b"\r\n".join(segments)


def _event(event: BookingEvent, uid: str, now: datetime, minimal: bool) -> list[str]:
    summary = "Запись" if minimal else event.summary
    lines = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{_date(event.updated_at)}",
             f"DTSTART:{_date(event.starts_at)}", f"DTEND:{_date(event.ends_at)}",
             f"CREATED:{_date(event.created_at)}", f"LAST-MODIFIED:{_date(event.updated_at)}",
             f"SEQUENCE:{event.sequence}", f"STATUS:{event.status.value}",
             f"SUMMARY:{_text(summary)}"]
    if not minimal:
        if event.color is not None:
            lines.append("X-TIMEPOLIS-COLOR:" + event.color.upper())
        if event.address and event.address.strip():
            lines.append("LOCATION:" + _text(event.address))
        detail = [f"{label}: {value}" for label, value in (
            ("Организация", event.organization), ("Мастер", event.staff),
            ("Услуга", event.service)) if value and value.strip()]
        if event.description and event.description.strip():
            detail.append(event.description)
        if detail:
            lines.append("DESCRIPTION:" + _text("\n".join(detail)))
        if event.url:
            lines.append("URL:" + event.url)
    if event.status is not EventStatus.CANCELLED:
        start = utc_datetime(event.starts_at)
        current = utc_datetime(now)
        for minutes in sorted(event.reminders, reverse=True):
            # Subtraction by comparison avoids datetime underflow for early dates.
            if start - current <= timedelta(minutes=minutes):
                continue
            lines += ["BEGIN:VALARM", f"TRIGGER:-PT{minutes}M", "ACTION:DISPLAY",
                      "DESCRIPTION:" + _text(summary), "END:VALARM"]
    lines.append("END:VEVENT")
    return lines


def generate_calendar(events: Iterable[BookingEvent], *, now: datetime,
                      namespace: UUID, minimal: bool = False) -> bytes:
    """Generate a nonempty standalone calendar; reject duplicate UIDs atomically."""
    utc_datetime(now)
    if type(minimal) is not bool:
        raise CalendarValidationError("minimal must be boolean")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Booking Calendar//ICS Export 1//EN",
             "CALSCALE:GREGORIAN"]
    seen: set[str] = set()
    for event in events:
        validate_event(event, now=now, namespace=namespace)
        uid = make_uid(event.organization_id, event.booking_id, namespace=namespace)
        if uid in seen:
            raise CalendarValidationError("Duplicate calendar UID")
        seen.add(uid)
        lines.extend(_event(event, uid, now, minimal))
    if not seen:
        raise CalendarValidationError("Calendar must contain at least one event")
    lines.append("END:VCALENDAR")
    return b"\r\n".join(_fold(line) for line in lines) + b"\r\n"


def generate_ics(event: BookingEvent, *, now: datetime, namespace: UUID,
                 minimal: bool = False) -> bytes:
    return generate_calendar((event,), now=now, namespace=namespace, minimal=minimal)
