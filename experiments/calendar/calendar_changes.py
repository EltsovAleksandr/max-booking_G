"""Immutable input operations and output contracts for the calendar projection."""
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from .calendar_models import BookingEvent


class BookingStatus(StrEnum):
    """CRM visit outcome, not the RFC 5545 VEVENT status."""

    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    NO_SHOW = "no_show"


class ChangeKind(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    CANCEL_CLIENT = "cancel_client"
    CANCEL_OWNER = "cancel_owner"
    COMPLETE = "complete"
    NO_SHOW = "no_show"
    CRM_ONLY = "crm_only"


class Outcome(StrEnum):
    APPLIED = "applied"
    NO_CHANGE = "no_change"
    DUPLICATE = "duplicate"
    STALE = "stale"


class DeliveryKind(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    CANCEL = "cancel"


@dataclass(frozen=True, slots=True, kw_only=True)
class CalendarContent:
    """Complete, approved public projection, not a CRM entity or arbitrary patch.

    An UPDATE replaces this projection; None explicitly removes an optional field.
    The source must authorize those fields before constructing this object.
    """
    summary: str
    starts_at: datetime
    ends_at: datetime
    timezone: str
    organization: str | None = None
    staff: str | None = None
    service: str | None = None
    address: str | None = None
    description: str | None = None
    url: str | None = None
    reminders: tuple[int, ...] = (1440, 120)


@dataclass(frozen=True, slots=True, kw_only=True)
class Operation:
    organization_id: int
    booking_id: int
    operation_id: str
    source_revision: int
    occurred_at: datetime
    kind: ChangeKind
    content: CalendarContent | None = None


@dataclass(frozen=True, slots=True)
class Receipt:
    operation_id: str
    source_revision: int
    fingerprint: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CalendarState:
    """Serialize/persist atomically in a future adapter; never export receipts."""
    uid: str
    event: BookingEvent
    crm_status: BookingStatus
    source_revision: int
    last_operation_at: datetime
    receipts: tuple[Receipt, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class DeliveryIntent:
    """A versioned intent, NOT a sent notification or an Outbox row."""
    uid: str
    sequence: int
    kind: DeliveryKind
    changed_at: datetime
    operation_id: str
    idempotency_key: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OperationResult:
    state: CalendarState
    outcome: Outcome
    changed_fields: tuple[str, ...] = ()
    delivery: DeliveryIntent | None = None

    @property
    def needs_delivery(self) -> bool:
        return self.delivery is not None
