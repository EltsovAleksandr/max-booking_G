"""Neutral time-block ICS components; bookings still use the existing generator."""
from datetime import datetime
import hashlib
import hmac
from uuid import UUID

from .calendar_scopes import BlockKind, BlockPresentation, TimeBlock, resolve_color
from .calendar_validation import utc_datetime
from .ics_generator import _date, _fold, _text
from .subscription_tokens import SubscriptionError


def block_uid(block: TimeBlock | BlockPresentation, namespace: UUID) -> str:
    # Separate domain and UID alphabet from booking UIDs; no external ID.
    view = block if isinstance(block, BlockPresentation) else BlockPresentation(block=block)
    block = view.block
    value = f"{block.kind.value}:{block.organization_id or 0}:{block.subject_id}:{block.id}"
    if view.shared_identity is not None:
        value += f":shared:{view.shared_identity[0]}:{view.shared_identity[1]}"
    return "block-" + hmac.new(namespace.bytes, value.encode("ascii"), hashlib.sha256).hexdigest()


def render_block(block: TimeBlock | BlockPresentation, *, now: datetime, namespace: UUID,
                 subscription_color: str | None = None) -> bytes:
    view = block if isinstance(block, BlockPresentation) else BlockPresentation(block=block)
    block = view.block
    if utc_datetime(block.updated_at) > utc_datetime(now):
        raise SubscriptionError("Invalid block snapshot")
    kind = {BlockKind.BREAK: "перерыв", BlockKind.BLOCK: "занят",
            BlockKind.LEAVE: "отпуск", BlockKind.EXCEPTION: "занят",
            BlockKind.PERSONAL_BUSY: "личная занятость"}[block.kind]
    summary = ((view.staff_name + " — " if view.staff_name else "") + kind
               if view.describe_kind else "Занято")
    color = resolve_color(subscription_color, view.staff_color, view.organization_color)
    lines = ["BEGIN:VEVENT", "UID:" + block_uid(view, namespace),
             "DTSTAMP:" + _date(block.updated_at), "CREATED:" + _date(block.created_at),
             "LAST-MODIFIED:" + _date(block.updated_at),
             "SEQUENCE:" + str(block.sequence),
             "DTSTART:" + _date(block.starts_at), "DTEND:" + _date(block.ends_at),
             "STATUS:CONFIRMED", "TRANSP:OPAQUE", "SUMMARY:" + _text(summary)]
    if color is not None:
        lines.append("X-TIMEPOLIS-COLOR:" + color)
    lines.append("END:VEVENT")
    return b"\r\n".join(_fold(line) for line in lines) + b"\r\n"
