"""Input DTO only; never pass a database booking object here."""
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class EventStatus(StrEnum):
    CONFIRMED = "CONFIRMED"
    TENTATIVE = "TENTATIVE"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True, kw_only=True)
class BookingEvent:
    organization_id: int
    booking_id: int
    summary: str
    starts_at: datetime
    ends_at: datetime
    timezone: str
    created_at: datetime
    updated_at: datetime
    organization: str | None = None
    staff: str | None = None
    service: str | None = None
    address: str | None = None
    description: str | None = None
    url: str | None = None
    status: EventStatus = EventStatus.CONFIRMED
    sequence: int = 0
    reminders: tuple[int, ...] = (1440, 120)
    color: str | None = None  # optional authorized presentation metadata
