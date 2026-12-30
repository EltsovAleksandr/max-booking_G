"""Pure local-calendar rules. All booking comparisons use absolute UTC."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

Interval = tuple[datetime, datetime]
Minutes = tuple[int, int]
STEP = 15
HORIZON_DAYS = 30
MIN_LEAD = timedelta(hours=1)
ONE_MINUTE = timedelta(minutes=1)


def zone(value: str) -> ZoneInfo:
    if (
        not isinstance(value, str)
        or value.startswith(("/", ".", "posix/", "right/"))
        or (value != "UTC" and "/" not in value)
    ):
        raise ValueError("IANA timezone required")
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("IANA timezone required") from None


def utc(value: datetime) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("Timestamp must include UTC offset")
    return value.astimezone(UTC)


def minute_bounds(start: int, end: int) -> Minutes:
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= 1440:
        raise ValueError("Invalid local interval")
    return start, end


def local_instants(day: date, minute: int, tz: ZoneInfo) -> tuple[datetime, ...]:
    naive = datetime.combine(day, time.min) + timedelta(minutes=minute)
    result = set()
    for fold in (0, 1):
        instant = naive.replace(tzinfo=tz, fold=fold).astimezone(UTC)
        if instant.astimezone(tz).replace(tzinfo=None) == naive:
            result.add(instant)
    return tuple(sorted(result))


def unite(intervals: list[Interval]) -> list[Interval]:
    result: list[Interval] = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def working_intervals(
    day: date,
    tz: ZoneInfo,
    weekly: list[Minutes],
    exceptions: list[tuple[str, int | None, int | None]],
) -> list[Interval]:
    if any(kind == "closed" for kind, _, _ in exceptions):
        return []
    replacements = [
        (a, b)
        for kind, a, b in exceptions
        if kind == "replace" and a is not None and b is not None
    ]
    blocks = [
        (a, b)
        for kind, a, b in exceptions
        if kind == "block" and a is not None and b is not None
    ]
    minutes = set()
    for a, b in replacements or weekly:
        minutes.update(range(*minute_bounds(a, b)))
    for a, b in blocks:
        minutes.difference_update(range(*minute_bounds(a, b)))
    # Map each valid local minute to absolute minutes, skipping gaps and
    # representing both folds. Merge in UTC, not by naive wall-clock comparison.
    spans = [
        (instant, instant + ONE_MINUTE)
        for minute in sorted(minutes)
        for instant in local_instants(day, minute, tz)
    ]
    return unite(spans)


def within_day(start: datetime, end: datetime, day: date, tz: ZoneInfo) -> bool:
    # Preserve the already-audited ICS rule: both boundaries must have
    # the same local date. Half-open applies to *overlap*, not this policy.
    return start.astimezone(tz).date() == day and end.astimezone(tz).date() == day


def eligible(start: datetime, now: datetime, tz: ZoneInfo) -> bool:
    start, now = utc(start), utc(now)
    local = start.astimezone(tz)
    return (
        local.second == 0
        and local.microsecond == 0
        and local.minute % STEP == 0
        and start >= now + MIN_LEAD
        and local.date() <= now.astimezone(tz).date() + timedelta(days=HORIZON_DAYS)
    )


def covers(
    working: list[Interval], start: datetime, end: datetime, tz: ZoneInfo
) -> bool:
    start, end = utc(start), utc(end)
    return (
        end > start
        and within_day(start, end, start.astimezone(tz).date(), tz)
        and any(a <= start and end <= b for a, b in working)
    )


def free_starts(
    day: date,
    tz: ZoneInfo,
    now: datetime,
    duration: int,
    working: list[Interval],
    busy: list[Interval],
) -> list[datetime]:
    if type(duration) is not int or duration <= 0 or duration > 1500:
        # Even a 25-hour DST day cannot hold longer visits without midnight.
        return []
    result = []
    for minute in range(0, 1440, STEP):
        for start in local_instants(day, minute, tz):
            end = start + timedelta(minutes=duration)
            if (
                eligible(start, now, tz)
                and covers(working, start, end, tz)
                and not any(utc(a) < end and start < utc(b) for a, b in busy)
            ):
                result.append(start)
    return sorted(result)
