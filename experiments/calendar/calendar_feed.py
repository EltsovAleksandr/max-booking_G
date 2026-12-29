"""Pure projection and authenticated bearer feed response (no HTTP endpoint)."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
import re
from uuid import UUID

from .calendar_scopes import BlockPresentation, TimeBlock, resolve_color
from .calendar_projection import block_uid, render_block
from .calendar_changes import BookingStatus
from .calendar_models import BookingEvent
from .calendar_subscriptions import Detail, SubscriptionSettings, SubscriptionStatus
from .calendar_validation import utc_datetime, zone
from .ics_generator import generate_calendar, make_uid, _fold, _text
from .subscription_repository import DisplayField, FeedEntry, StoredSubscription, SubscriptionRepository, SubscriptionRead
from .subscription_tokens import AccessDenied, SubscriptionError, token_digest


@dataclass(frozen=True, slots=True)
class FeedResponse:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes = field(default=b"", repr=False)


_CACHE = (("Cache-Control", "private, no-store, max-age=0"),
          ("Referrer-Policy", "no-referrer"),
          ("X-Content-Type-Options", "nosniff"))
_HEADER = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Booking Calendar//ICS Export 1//EN\r\nCALSCALE:GREGORIAN\r\n"
# RFC 5545 requires at least one component. A UTC VTIMEZONE makes the
# zero-VEVENT representation syntactically valid without a fake appointment.
_EMPTY_COMPONENT = (b"BEGIN:VTIMEZONE\r\nTZID:UTC\r\nBEGIN:STANDARD\r\n"
                    b"DTSTART:19700101T000000\r\nTZOFFSETFROM:+0000\r\n"
                    b"TZOFFSETTO:+0000\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n")


def _project(entry: FeedEntry, settings: SubscriptionSettings) -> BookingEvent:
    event, grant = entry.state.event, entry.grant
    def allowed(which: DisplayField) -> bool:
        return (settings.detail is Detail.SELECTED and which in grant.fields
                and getattr(settings, "show_" + which.value))
    details = []
    if allowed(DisplayField.DESCRIPTION) and event.description:
        details.append(event.description)
    if allowed(DisplayField.PRICE) and grant.price_kopecks is not None:
        rub, kop = divmod(grant.price_kopecks, 100)
        details.append(f"{'Фактическая стоимость' if grant.actual_price else 'Стоимость услуги'}: {rub}.{kop:02d} RUB")
    if (allowed(DisplayField.PHONE) and grant.is_master and grant.phone_permission
            and grant.phone):
        details.append("Телефон клиента: " + grant.phone)
    alarms = (settings.reminder_minutes if settings.show_reminders
              and DisplayField.REMINDERS in grant.fields
              and entry.state.crm_status is BookingStatus.CONFIRMED else ())
    # Never reuse arbitrary summary or URL; derive summary from authorized labels.
    return replace(event, summary=(event.service or "Запись") if allowed(DisplayField.SERVICE)
                   else ("Занято" if entry.busy_only else "Запись"),
                   organization=event.organization if allowed(DisplayField.ORGANIZATION) else None,
                   service=event.service if allowed(DisplayField.SERVICE) else None,
                   staff=event.staff if allowed(DisplayField.STAFF) else None,
                   address=event.address if allowed(DisplayField.ADDRESS) else None,
                   description="\n".join(details) or None, url=None, reminders=alarms,
                   color=resolve_color(settings.color,
                        entry.staff_color if allowed(DisplayField.STAFF) else None,
                        entry.organization_color if allowed(DisplayField.ORGANIZATION) else None))


def render_feed(entries: Iterable[FeedEntry], settings: SubscriptionSettings, *,
                now: datetime, namespace: UUID, blocks: Iterable[TimeBlock | BlockPresentation] = ()) -> bytes:
    current = utc_datetime(now)
    timezone = zone(settings.timezone)
    local_day = current.astimezone(timezone).date().toordinal()
    make_uid(1, 1, namespace=namespace)
    seen: dict[str, FeedEntry] = {}
    selected: dict[str, BookingEvent] = {}
    for entry in entries:
        state = entry.state
        event = state.event
        uid = make_uid(event.organization_id, event.booking_id, namespace=namespace)
        if uid != state.uid:
            raise SubscriptionError("Calendar identity mismatch")
        # Fail closed on inconsistent duplicate snapshots/grants. The trusted
        # repository normally returns one current grant and state per booking.
        if uid in seen:
            if seen[uid] != entry:
                raise SubscriptionError("Conflicting calendar snapshots")
            continue
        seen[uid] = entry
        day = utc_datetime(event.starts_at).astimezone(timezone).date().toordinal()
        if local_day - settings.past_days <= day <= local_day + settings.future_days:
            selected[uid] = _project(entry, settings)
    ordered = sorted(selected.values(), key=lambda e: (
        utc_datetime(e.starts_at), e.organization_id, e.booking_id))
    metadata = _fold("X-WR-TIMEZONE:" + _text(settings.timezone)) + b"\r\n"
    unique_blocks: dict[str, BlockPresentation] = {}
    for raw in blocks:
        block = raw if isinstance(raw, BlockPresentation) else BlockPresentation(block=raw)
        if settings.detail is not Detail.SELECTED or not settings.show_staff:
            block = replace(block, staff_name=None, staff_color=None, describe_kind=False)
        if settings.detail is not Detail.SELECTED or not settings.show_organization:
            block = replace(block, organization_color=None)
        uid = block_uid(block, namespace)
        if uid in unique_blocks and unique_blocks[uid] != block:
            raise SubscriptionError("Conflicting time blocks")
        unique_blocks[uid] = block
    block_body = b"".join(render_block(block, now=current, namespace=namespace, subscription_color=settings.color)
                          for uid, block in sorted(unique_blocks.items(),
                              key=lambda pair: (utc_datetime(pair[1].block.starts_at), pair[0]))
                          if (local_day - settings.past_days <=
                              (utc_datetime(block.block.ends_at) - timedelta(microseconds=1)).astimezone(timezone).date().toordinal()
                              and utc_datetime(block.block.starts_at).astimezone(timezone).date().toordinal()
                              <= local_day + settings.future_days))
    if not ordered:
        return _HEADER + metadata + (block_body or _EMPTY_COMPONENT) + b"END:VCALENDAR\r\n"
    # Existing serializer performs validation, UID generation, folding, UTC
    # conversion and alarm filtering. Keep its standalone contract unchanged.
    body = generate_calendar(ordered, now=current, namespace=namespace)
    return body.replace(b"CALSCALE:GREGORIAN\r\n", b"CALSCALE:GREGORIAN\r\n" + metadata, 1).removesuffix(b"END:VCALENDAR\r\n") + block_body + b"END:VCALENDAR\r\n"


def _matches_etag(value: str | None, etag: str) -> bool:
    if not isinstance(value, str):
        return False
    if value.strip() == "*":
        return True
    # Our tags contain only hex. Parse valid lists including quoted commas;
    # malformed input is conservatively treated as a cache miss.
    pattern = r'(?:W/)?"[\x21\x23-\x7e\x80-\xff]*"'
    if not re.fullmatch(r"\s*" + pattern + r"(?:\s*,\s*" + pattern + r")*\s*", value):
        return False
    return any(tag.removeprefix("W/") == etag for tag in re.findall(pattern, value))


class CalendarFeed:
    def __init__(self, repository: SubscriptionRepository, *, clock: Callable[[], datetime],
                 namespace: UUID) -> None:
        make_uid(1, 1, namespace=namespace)
        self._repo = repository
        self._clock = clock
        self._namespace = namespace

    @staticmethod
    def _active(tx: SubscriptionRead, digest: bytes) -> StoredSubscription:
        record = tx.find_digest(digest)
        if (record is None
                or record.subscription.status is not SubscriptionStatus.ACTIVE
                or not tx.profile_active(record.subscription.profile_id)):
            raise AccessDenied("Calendar unavailable")
        return record

    def get(self, token: str, *, if_none_match: str | None = None) -> FeedResponse:
        try:
            digest = token_digest(token)
            with self._repo.read_transaction() as tx:
                now = self._clock()
                record = self._active(tx, digest)
                sub = record.subscription
                snapshot = tx.feed_snapshot(sub)
            # Render outside the repository lock. No response bytes escape
            # until a second consistent, live authorization check.
            body = render_feed(snapshot.entries, sub.settings, now=now,
                               namespace=self._namespace, blocks=snapshot.blocks)
            # Hash immutable, locally rendered bytes outside the lock. The
            # tag is never returned or matched until live access is confirmed.
            etag = '"' + sha256(body).hexdigest() + '"'
            headers = _CACHE + (("Content-Type", "text/calendar; charset=utf-8"),
                                ("ETag", etag))
            with self._repo.usage_transaction(sub.id) as tx:
                if self._active(tx, digest) != record or tx.feed_snapshot(sub) != snapshot:
                    raise AccessDenied("Calendar unavailable")
                tx.record_use(sub.id, now=now)
                if _matches_etag(if_none_match, etag):
                    return FeedResponse(304, headers)
                return FeedResponse(200, headers, body)
        except AccessDenied:
            return FeedResponse(404, _CACHE)
