"""Bounded keyset pages for the private experimental API.

Cursors are positioning hints, never authorization. Scope is checked again
for each page. The time partition uses the first page's as-of instant.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from sqlalchemy import and_, not_, tuple_
from .time_rules import utc


class InvalidCursor(ValueError):
    pass


def encode(scope: str, position: list) -> str:
    return (
        base64.urlsafe_b64encode(
            json.dumps([1, scope, position], separators=(",", ":")).encode()
        )
        .decode()
        .rstrip("=")
    )


def decode(cursor: str | None, scope: str) -> list | None:
    if cursor is None:
        return None
    try:
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 512:
            raise ValueError()
        data = json.loads(
            base64.b64decode(
                cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
            )
        )
        if (
            not isinstance(data, list)
            or len(data) != 3
            or type(data[0]) is not int
            or data[0] != 1
            or data[1] != scope
            or not isinstance(data[2], list)
        ):
            raise ValueError()
        return data[2]
    except (ValueError, TypeError, UnicodeError, binascii.Error):
        raise InvalidCursor("invalid_cursor") from None


def positive_id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidCursor("invalid_cursor")
    return value


def parse_time(value):
    try:
        if not isinstance(value, str):
            raise ValueError()
        return utc(datetime.fromisoformat(value))
    except (ValueError, OverflowError, TypeError):
        raise InvalidCursor("invalid_cursor") from None


def id_page(c, query, id_col, *, scope, cursor, limit):
    pos = decode(cursor, scope)
    if pos is not None:
        if len(pos) != 1:
            raise InvalidCursor("invalid_cursor")
        query = query.where(id_col > positive_id(pos[0]))
    result = [
        dict(r) for r in c.execute(query.order_by(id_col).limit(limit + 1)).mappings()
    ]
    visible = result[:limit]
    return {
        "items": visible,
        "next_cursor": encode(scope, [visible[-1]["id"]])
        if len(result) > limit
        else None,
    }


def booking_page(c, query, table, *, scope, cursor, limit, now, view):
    if view not in ("upcoming", "history"):
        raise InvalidCursor("invalid_cursor")
    now = utc(now)
    pos = decode(cursor, scope)
    as_of = now
    if pos is not None:
        if len(pos) != 3:
            raise InvalidCursor("invalid_cursor")
        as_of = parse_time(pos[0])
        if as_of > now:
            raise InvalidCursor("invalid_cursor")
        start = parse_time(pos[1])
        id_ = positive_id(pos[2])
        pair = tuple_(table.c.starts_at, table.c.id)
        query = query.where(
            pair > tuple_(start, id_)
            if view == "upcoming"
            else pair < tuple_(start, id_)
        )
    upcoming = and_(table.c.status == "confirmed", table.c.ends_at > as_of)
    query = query.where(upcoming if view == "upcoming" else not_(upcoming))
    order = (
        (table.c.starts_at, table.c.id)
        if view == "upcoming"
        else (table.c.starts_at.desc(), table.c.id.desc())
    )
    result = [
        dict(r) for r in c.execute(query.order_by(*order).limit(limit + 1)).mappings()
    ]
    visible = result[:limit]
    next_cursor = (
        encode(
            scope,
            [
                as_of.isoformat(),
                utc(visible[-1]["starts_at"]).isoformat(),
                visible[-1]["id"],
            ],
        )
        if len(result) > limit
        else None
    )
    return {"items": visible, "next_cursor": next_cursor}
