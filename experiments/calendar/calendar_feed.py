"""Pure projection and authenticated bearer feed response (no HTTP endpoint)."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
import re
from uuid import UUID

from .calendar_changes import BookingStatus
from .calendar_models import BookingEvent
from .calendar_subscriptions import Detail, SubscriptionSettings, SubscriptionStatus
from .calendar_validation import utc_datetime, zone
from .ics_generator import generate_calendar, make_uid, _fold, _text
from .subscription_repository import DisplayField, FeedEntry, SubscriptionRepository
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
        details.append(f"Стоимость услуги: {rub}.{kop:02d} RUB")
    if (allowed(DisplayField.PHONE) and grant.is_master and grant.phone_permission
            and grant.phone):
        details.append("Телефон клиента: " + grant.phone)
    alarms = (event.reminders if settings.show_reminders
              and DisplayField.REMINDERS in grant.fields
              and entry.state.crm_status is BookingStatus.CONFIRMED else ())
    # Never reuse arbitrary summary or URL; derive summary from authorized labels.
    return replace(event, summary=(event.service or "Запись") if allowed(DisplayField.SERVICE)
                   else "Запись",
                   organization=event.organization if allowed(DisplayField.ORGANIZATION) else None,
                   service=event.service if allowed(DisplayField.SERVICE) else None,
                   staff=event.staff if allowed(DisplayField.STAFF) else None,
                   address=event.address if allowed(DisplayField.ADDRESS) else None,
                   description="\n".join(details) or None, url=None, reminders=alarms)


def render_feed(entries: Iterable[FeedEntry], settings: SubscriptionSettings, *,
                now: datetime, namespace: UUID) -> bytes:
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
    if not ordered:
        return _HEADER + metadata + _EMPTY_COMPONENT + b"END:VCALENDAR\r\n"
    # Existing serializer performs validation, UID generation, folding, UTC
    # conversion and alarm filtering. Keep its standalone contract unchanged.
    body = generate_calendar(ordered, now=current, namespace=namespace)
    return body.replace(b"CALSCALE:GREGORIAN\r\n", b"CALSCALE:GREGORIAN\r\n" + metadata, 1)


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

    def get(self, token: str, *, if_none_match: str | None = None) -> FeedResponse:
        try:
            digest = token_digest(token)
            # Hold a consistent snapshot including current profile, token,
            # settings, grants and events until the response is constructed.
            with self._repo.transaction() as tx:
                record = tx.find_digest(digest)
                if (record is None
                        or record.subscription.status is not SubscriptionStatus.ACTIVE
                        or not tx.profile_active(record.subscription.profile_id)):
                    raise AccessDenied("Calendar unavailable")
                sub = record.subscription
                body = render_feed(tx.events_for(sub.profile_id), sub.settings,
                                   now=self._clock(), namespace=self._namespace)
                etag = '"' + sha256(body).hexdigest() + '"'
                headers = _CACHE + (("Content-Type", "text/calendar; charset=utf-8"),
                                    ("ETag", etag))
                if _matches_etag(if_none_match, etag):
                    return FeedResponse(304, headers)
                return FeedResponse(200, headers, body)
        except AccessDenied:
            return FeedResponse(404, _CACHE)
