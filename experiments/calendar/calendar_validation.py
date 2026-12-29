"""Strict boundary validation for a booking snapshot."""
from datetime import datetime, timezone
from ipaddress import ip_address
import re
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .calendar_models import BookingEvent, EventStatus

UTC = timezone.utc


class CalendarValidationError(ValueError):
    """Invalid input, without embedding sensitive input values in the error."""


def zone(name: str) -> ZoneInfo:
    if not isinstance(name, str) or not name or name.startswith(("/", ".")):
        raise CalendarValidationError("Expected an IANA timezone")
    if name.startswith(("posix/", "right/")) or (name != "UTC" and "/" not in name):
        raise CalendarValidationError("Expected an IANA timezone")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise CalendarValidationError("Unknown IANA timezone") from None


def utc_datetime(value: datetime, *, precise: bool = False) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise CalendarValidationError("Timezone-aware datetime required")
    try:
        if value.utcoffset() is None:
            raise CalendarValidationError("Timezone-aware datetime required")
        utc = value.astimezone(UTC)
        back = utc.astimezone(value.tzinfo)
        if back.replace(tzinfo=None) != value.replace(tzinfo=None) or back.utcoffset() != value.utcoffset():
            raise CalendarValidationError("Nonexistent or inconsistent local datetime")
        if isinstance(value.tzinfo, ZoneInfo) and back.fold != value.fold:
            raise CalendarValidationError("Invalid fold for local datetime")
    except (OverflowError, TypeError):
        raise CalendarValidationError("Datetime outside supported range") from None
    if precise and utc.microsecond:
        raise CalendarValidationError("Event times must use whole seconds")
    return utc


def local_datetime(value: datetime, timezone_name: str, *, fold: int | None = None) -> datetime:
    """Resolve naive wall time; require explicit fold for ambiguous times."""
    if not isinstance(value, datetime) or value.tzinfo is not None:
        raise CalendarValidationError("Expected a naive wall datetime")
    if fold is not None and (type(fold) is not int or fold not in (0, 1)):
        raise CalendarValidationError("Fold must be 0 or 1")
    z = zone(timezone_name)
    candidates = {}
    for f in (0, 1):
        candidate = value.replace(tzinfo=z, fold=f)
        try:
            instant = utc_datetime(candidate)
        except CalendarValidationError:
            continue
        candidates[f] = (instant, candidate)
    if not candidates:
        raise CalendarValidationError("Nonexistent local time")
    if fold is not None:
        if fold not in candidates:
            raise CalendarValidationError("Invalid fold for local time")
        return candidates[fold][1]
    if len({instant for instant, _ in candidates.values()}) > 1:
        raise CalendarValidationError("Ambiguous local time: supply fold")
    return next(iter(candidates.values()))[1]


def validate_text(value: str | None, *, required: bool = False) -> None:
    if value is None:
        if required:
            raise CalendarValidationError("Required text missing")
        return
    if not isinstance(value, str):
        raise CalendarValidationError("Expected text")
    if required and not value.strip():
        raise CalendarValidationError("Required text empty")
    if any((ord(c) < 32 and c not in "\r\n\t") or 127 <= ord(c) <= 159
           or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise CalendarValidationError("Unsupported control character in text")


def validate_url(value: str | None) -> None:
    """Only public HTTPS URLs; no query, fragment, credentials or encoded controls."""
    if value is None:
        return
    if (not isinstance(value, str) or not value.startswith("https://") or
        re.search(r"[^!-~]|[\\<>\"{}|^`]", value) or
        re.search(r"%(?![0-9A-Fa-f]{2})|%(?:0[0-9A-Fa-f]|1[0-9A-Fa-f]|7[fF])", value)
        or "?" in value or "#" in value):
        raise CalendarValidationError("Expected a public HTTPS URL without query or fragment")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if not host or parts.username is not None or parts.password is not None or parts.port == 0:
            raise ValueError
        if parts.netloc.endswith(":") or not re.fullmatch(r"(?:\[[A-Fa-f0-9:.]+\]|[A-Za-z0-9.-]+)(?::[0-9]+)?", parts.netloc):
            raise ValueError
        if not re.fullmatch(r"(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*", parts.path):
            raise ValueError
        try:
            addr = ip_address(host)
        except ValueError:
            if (len(host) > 253 or "." not in host or
                not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", p)
                        for p in host.split(".")) or host.rsplit(".", 1)[1].isdigit()):
                raise ValueError
        else:
            if not addr.is_global:
                raise ValueError
    except ValueError:
        raise CalendarValidationError("Invalid public HTTPS URL") from None


def validate_identity(organization_id: int, booking_id: int, namespace: UUID) -> None:
    for value in (organization_id, booking_id):
        if type(value) is not int or not 1 <= value <= 2**63 - 1:
            raise CalendarValidationError("Identity must be a positive BIGINT")
    if not isinstance(namespace, UUID) or namespace.version != 4:
        raise CalendarValidationError("A stable, private UUIDv4 namespace is required")


def validate_event(event: BookingEvent, *, now: datetime, namespace: UUID) -> None:
    if not isinstance(event, BookingEvent):
        raise CalendarValidationError("Expected BookingEvent DTO")
    validate_identity(event.organization_id, event.booking_id, namespace)
    z = zone(event.timezone)
    start, end = utc_datetime(event.starts_at, precise=True), utc_datetime(event.ends_at, precise=True)
    if end <= start:
        raise CalendarValidationError("End must be strictly after start")
    if start.astimezone(z).date() != end.astimezone(z).date():
        raise CalendarValidationError("Booking cannot cross organization midnight")
    current = utc_datetime(now)
    created, updated = utc_datetime(event.created_at), utc_datetime(event.updated_at)
    if created > updated or updated > current:
        raise CalendarValidationError("Require created_at <= updated_at <= now")
    if not isinstance(event.status, EventStatus):
        raise CalendarValidationError("Unknown event status")
    if type(event.sequence) is not int or not 0 <= event.sequence <= 2**31 - 1:
        raise CalendarValidationError("Invalid SEQUENCE")
    validate_text(event.summary, required=True)
    for value in (event.organization, event.staff, event.service, event.address, event.description):
        validate_text(value)
    validate_url(event.url)
    if event.color is not None and (not isinstance(event.color, str)
                                    or not re.fullmatch(r"#[0-9A-Fa-f]{6}", event.color)):
        raise CalendarValidationError("Invalid calendar color")
    reminders = event.reminders
    if not isinstance(reminders, tuple) or len(reminders) > 3:
        raise CalendarValidationError("At most three reminder intervals in a tuple")
    if any(type(n) is not int or not 15 <= n <= 10080 for n in reminders):
        raise CalendarValidationError("Reminder interval must be 15 to 10080 minutes")
    if len(set(reminders)) != len(reminders):
        raise CalendarValidationError("Duplicate reminders")
