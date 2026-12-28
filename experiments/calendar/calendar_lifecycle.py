"""Pure reducer over an authorized, ordered booking projection.

No system clock, storage, transport or real calendar integration.
"""
from dataclasses import fields, replace
from datetime import datetime
from hashlib import sha256
import json
import re
from uuid import UUID

from .calendar_changes import (BookingStatus, CalendarContent, CalendarState,
                               ChangeKind, DeliveryIntent, DeliveryKind,
                               Operation, OperationResult, Outcome, Receipt)
from .calendar_models import BookingEvent, EventStatus
from .calendar_validation import (CalendarValidationError, utc_datetime,
                                  validate_event, validate_identity)
from .ics_generator import generate_ics, make_uid

MAX_SEQUENCE = 2**31 - 1
MAX_SOURCE_REVISION = 2**63 - 1
INITIAL_SEQUENCE = 0
INITIAL_SOURCE_REVISION = 1


class LifecycleError(CalendarValidationError):
    """Rejected transition; the caller's state remains unchanged."""


class OperationConflict(LifecycleError):
    """The same operation ID was previously applied with different content."""


class RevisionGap(LifecycleError):
    """Missing predecessor: retry only after the missing operation arrives."""


class SequenceExhausted(LifecycleError):
    """Calendar SEQUENCE cannot be incremented within RFC integer range."""


def _normalized_text(value: str | None) -> str | None:
    # Validation runs first, so no arbitrary object is coerced into a string.
    if value is None or not value.strip():
        return None
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _event_from_content(op: Operation, *, now: datetime, namespace: UUID,
                        timestamp: datetime) -> BookingEvent:
    content = op.content
    if not isinstance(content, CalendarContent):
        raise LifecycleError("Expected an approved CalendarContent")
    e = BookingEvent(
        organization_id=op.organization_id, booking_id=op.booking_id,
        summary=content.summary, starts_at=content.starts_at,
        ends_at=content.ends_at, timezone=content.timezone,
        created_at=timestamp, updated_at=timestamp,
        organization=content.organization, staff=content.staff,
        service=content.service, address=content.address,
        description=content.description, url=content.url,
        reminders=content.reminders)
    validate_event(e, now=now, namespace=namespace)
    # Compare actual instants, including the two folds of an ambiguous local time.
    # Normalize only differences which do not change the standalone ICS representation.
    return replace(e, starts_at=utc_datetime(e.starts_at, precise=True),
                   ends_at=utc_datetime(e.ends_at, precise=True),
                   summary=e.summary.replace("\r\n", "\n").replace("\r", "\n"),
                   organization=_normalized_text(e.organization),
                   staff=_normalized_text(e.staff), service=_normalized_text(e.service),
                   address=_normalized_text(e.address), description=_normalized_text(e.description),
                   reminders=tuple(sorted(e.reminders, reverse=True)))


_CONTENT_FIELDS = tuple(f.name for f in fields(CalendarContent))


def _fingerprint(op: Operation, timestamp: datetime,
                 candidate: BookingEvent | None) -> str:
    content = None if candidate is None else {
        name: getattr(candidate, name) for name in _CONTENT_FIELDS
    }
    def encode(value: object) -> str:
        if isinstance(value, datetime):
            return value.isoformat()
        raise TypeError("Unsupported fingerprint value")
    payload = json.dumps({
        "organization": op.organization_id, "booking": op.booking_id,
        "revision": op.source_revision, "kind": op.kind.value,
        "occurred_at": timestamp, "content": content,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=encode)
    return sha256(payload.encode("utf-8")).hexdigest()


def _check_state(state: CalendarState, *, now: datetime, namespace: UUID) -> None:
    if not isinstance(state, CalendarState):
        raise LifecycleError("Expected CalendarState")
    validate_event(state.event, now=now, namespace=namespace)
    expected = make_uid(state.event.organization_id, state.event.booking_id, namespace=namespace)
    if state.uid != expected:
        raise LifecycleError("State identity or namespace mismatch")
    if not isinstance(state.crm_status, BookingStatus):
        raise LifecycleError("Invalid CRM status")
    expected_status = (EventStatus.CANCELLED if state.crm_status is BookingStatus.CANCELLED
                       else EventStatus.CONFIRMED)
    if state.event.status is not expected_status:
        raise LifecycleError("Inconsistent calendar status")
    if (type(state.source_revision) is not int
            or not INITIAL_SOURCE_REVISION <= state.source_revision <= MAX_SOURCE_REVISION):
        raise LifecycleError("Invalid state source revision")
    last = utc_datetime(state.last_operation_at, precise=True)
    if not utc_datetime(state.event.updated_at) <= last <= now:
        raise LifecycleError("Invalid state operation time")
    # The prototype retains every accepted revision, including no-op operations.
    # The production adapter will keep indexed receipts in PostgreSQL instead.
    if (not isinstance(state.receipts, tuple) or len(state.receipts) != state.source_revision
            or any(not isinstance(r, Receipt) or r.source_revision != i
                   for i, r in enumerate(state.receipts, 1))
            or len({r.operation_id for r in state.receipts}) != len(state.receipts)):
        raise LifecycleError("Incomplete or inconsistent receipt history")


def _intent(state: CalendarState, kind: DeliveryKind, op: Operation) -> DeliveryIntent:
    return DeliveryIntent(uid=state.uid, sequence=state.event.sequence, kind=kind,
                          changed_at=state.event.updated_at, operation_id=op.operation_id,
                          idempotency_key=f"{state.uid}:{state.event.sequence}")


def apply_operation(state: CalendarState | None, operation: Operation, *,
                    now: datetime, namespace: UUID) -> OperationResult:
    """Return a new immutable state and optional delivery intent.

    Source revisions are contiguous per booking, starting at 1. Duplicate IDs
    are checked before the stale-revision guard. An unknown old revision is
    ignored; a gap rejects without consuming an ID or modifying state.
    """
    current = utc_datetime(now)
    if not isinstance(operation, Operation):
        raise LifecycleError("Expected Operation")
    op = operation
    validate_identity(op.organization_id, op.booking_id, namespace)
    if not isinstance(op.kind, ChangeKind):
        raise LifecycleError("Invalid operation kind")
    if (not isinstance(op.operation_id, str)
            or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", op.operation_id)):
        raise LifecycleError("Invalid opaque operation ID")
    if (type(op.source_revision) is not int
            or not INITIAL_SOURCE_REVISION <= op.source_revision <= MAX_SOURCE_REVISION):
        raise LifecycleError("Invalid source revision")
    timestamp = utc_datetime(op.occurred_at, precise=True)
    if timestamp > current:
        raise LifecycleError("Operation time is in the future")
    candidate = None
    if op.kind in (ChangeKind.CREATE, ChangeKind.UPDATE):
        candidate = _event_from_content(op, now=current, namespace=namespace, timestamp=timestamp)
    elif op.content is not None:
        raise LifecycleError("This operation does not accept calendar content")
    fingerprint = _fingerprint(op, timestamp, candidate)
    receipt = Receipt(op.operation_id, op.source_revision, fingerprint)

    if state is None:
        if op.kind is not ChangeKind.CREATE or op.source_revision != INITIAL_SOURCE_REVISION:
            raise RevisionGap("Missing initial creation")
        assert candidate is not None
        event = replace(candidate, sequence=INITIAL_SEQUENCE)
        new = CalendarState(
            uid=make_uid(op.organization_id, op.booking_id, namespace=namespace),
            event=event, crm_status=BookingStatus.CONFIRMED,
            source_revision=op.source_revision, last_operation_at=timestamp,
            receipts=(receipt,))
        return OperationResult(state=new, outcome=Outcome.APPLIED,
                               changed_fields=_CONTENT_FIELDS,
                               delivery=_intent(new, DeliveryKind.CREATE, op))

    _check_state(state, now=current, namespace=namespace)
    if (op.organization_id, op.booking_id) != (state.event.organization_id, state.event.booking_id):
        raise LifecycleError("Operation targets a different booking")

    # Check IDs before revisions: reject a changed payload even on an old retry.
    for previous in state.receipts:
        if previous.operation_id == op.operation_id:
            if previous.fingerprint != fingerprint:
                raise OperationConflict("Operation ID reused with different content")
            return OperationResult(state=state, outcome=Outcome.DUPLICATE)

    if op.source_revision <= state.source_revision:
        return OperationResult(state=state, outcome=Outcome.STALE)
    if op.source_revision != state.source_revision + 1:
        raise RevisionGap("Missing predecessor revision")
    if timestamp < utc_datetime(state.last_operation_at):
        raise LifecycleError("Operation time precedes last accepted revision")
    if op.kind is ChangeKind.CREATE:
        raise LifecycleError("Booking already created")

    event, crm_status = state.event, state.crm_status
    changed: tuple[str, ...] = ()
    delivery_kind: DeliveryKind | None = None
    if op.kind is ChangeKind.UPDATE:
        if crm_status is not BookingStatus.CONFIRMED:
            raise LifecycleError("Cannot change a terminal booking")
        assert candidate is not None
        if candidate.timezone != event.timezone:
            raise LifecycleError("Organization timezone cannot be changed here")
        changed = tuple(name for name in _CONTENT_FIELDS
                        if getattr(candidate, name) != getattr(event, name))
        if changed:
            event = replace(candidate, created_at=event.created_at, sequence=event.sequence)
            delivery_kind = DeliveryKind.UPDATE
    elif op.kind in (ChangeKind.CANCEL_CLIENT, ChangeKind.CANCEL_OWNER):
        if crm_status in (BookingStatus.COMPLETED, BookingStatus.NO_SHOW):
            raise LifecycleError("Historical visit cannot be cancelled")
        if crm_status is BookingStatus.CONFIRMED:
            crm_status = BookingStatus.CANCELLED
            event = replace(event, status=EventStatus.CANCELLED)
            changed = ("status",)
            delivery_kind = DeliveryKind.CANCEL
        # Cancellation of an already cancelled booking is an accepted no-op.
    elif op.kind in (ChangeKind.COMPLETE, ChangeKind.NO_SHOW):
        target = (BookingStatus.COMPLETED if op.kind is ChangeKind.COMPLETE
                  else BookingStatus.NO_SHOW)
        if crm_status is not BookingStatus.CONFIRMED and crm_status is not target:
            raise LifecycleError("Incompatible terminal visit status")
        if timestamp < utc_datetime(event.starts_at):
            raise LifecycleError("Cannot record a visit outcome before its start")
        crm_status = target
        # Provisional policy: historical event remains CONFIRMED. Financial
        # outcome and no-show do not create invented VEVENT statuses.
    elif op.kind is not ChangeKind.CRM_ONLY:
        raise LifecycleError("Unsupported transition")

    if delivery_kind is not None:
        if state.event.sequence == MAX_SEQUENCE:
            raise SequenceExhausted("Calendar SEQUENCE exhausted")
        event = replace(event, sequence=state.event.sequence + 1, updated_at=timestamp)
        validate_event(event, now=current, namespace=namespace)

    new = replace(state, event=event, crm_status=crm_status,
                  source_revision=op.source_revision, last_operation_at=timestamp,
                  receipts=state.receipts + (receipt,))
    # APPLIED includes a CRM-only status transition, but delivery is independent.
    outcome = (Outcome.APPLIED if delivery_kind is not None or crm_status is not state.crm_status
               else Outcome.NO_CHANGE)
    return OperationResult(state=new, outcome=outcome, changed_fields=changed,
                           delivery=None if delivery_kind is None else _intent(new, delivery_kind, op))


def render_event(state: CalendarState, *, now: datetime, namespace: UUID,
                 minimal: bool = True) -> bytes:
    """Standalone snapshot only. Later reading may omit newly expired alarms."""
    _check_state(state, now=utc_datetime(now), namespace=namespace)
    return generate_ics(state.event, now=now, namespace=namespace, minimal=minimal)
