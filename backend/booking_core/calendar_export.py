"""Private one-event projection from a real test booking; reuse audited ICS."""

from datetime import datetime
from uuid import UUID
from sqlalchemy import select
from experiments.calendar.calendar_models import BookingEvent, EventStatus
from experiments.calendar.ics_generator import generate_ics
from . import schema as m
from .service import BookingCore, instant, require, row


def export_own_booking(
    core: BookingCore,
    actor: int,
    org: int,
    booking_id: int,
    *,
    now: datetime,
    namespace: UUID,
) -> bytes:
    # Only the actual client, not possession of a booking ID or a role claim.
    # Namespace is supplied by the future deployment config; never generated
    # per request or committed. This is not a public subscription endpoint.
    now = instant(now)
    with core.transaction() as c:
        core._actor(c, actor)
        core._org(c, org, active=False)
        b = core._booking(c, org, booking_id)
        require(b["client_profile_id"] == actor, "not_found", 404)
        settings = row(
            c,
            select(m.notification_settings).where(
                m.notification_settings.c.organization_id == org
            ),
        )
        reminders = (
            tuple(settings["reminder_minutes"])
            if settings["enabled"] and b["status"] == "confirmed"
            else ()
        )
        dto = BookingEvent(
            organization_id=org,
            booking_id=booking_id,
            summary="Запись",
            starts_at=instant(b["starts_at"]),
            ends_at=instant(b["ends_at"]),
            timezone=b["organization_timezone"],
            created_at=instant(b["created_at"]),
            updated_at=instant(b["updated_at"]),
            sequence=b["version"] - 1,
            status=EventStatus.CANCELLED
            if b["status"] == "cancelled"
            else EventStatus.CONFIRMED,
            reminders=reminders,
        )
        return generate_ics(dto, now=now, namespace=namespace, minimal=True)
