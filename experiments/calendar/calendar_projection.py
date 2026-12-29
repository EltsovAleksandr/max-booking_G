"""Neutral time-block ICS components; bookings still use the existing generator."""
from datetime import datetime
import hashlib
import hmac
from uuid import UUID

from .calendar_scopes import TimeBlock
from .calendar_validation import utc_datetime
from .ics_generator import _date, _fold
from .subscription_tokens import SubscriptionError


def block_uid(block: TimeBlock, namespace: UUID) -> str:
    # Separate domain and UID alphabet from booking UIDs; no external ID.
    value = f"{block.kind.value}:{block.organization_id or 0}:{block.subject_id}:{block.id}"
    return "block-" + hmac.new(namespace.bytes, value.encode("ascii"), hashlib.sha256).hexdigest()


def render_block(block: TimeBlock, *, now: datetime, namespace: UUID) -> bytes:
    if utc_datetime(block.updated_at) > utc_datetime(now):
        raise SubscriptionError("Invalid block snapshot")
    lines = ("BEGIN:VEVENT", "UID:" + block_uid(block, namespace),
             "DTSTAMP:" + _date(block.updated_at), "CREATED:" + _date(block.created_at),
             "LAST-MODIFIED:" + _date(block.updated_at),
             "SEQUENCE:" + str(block.sequence),
             "DTSTART:" + _date(block.starts_at), "DTEND:" + _date(block.ends_at),
             "STATUS:CONFIRMED", "TRANSP:OPAQUE", "SUMMARY:Занято", "END:VEVENT")
    return b"\r\n".join(_fold(line) for line in lines) + b"\r\n"
