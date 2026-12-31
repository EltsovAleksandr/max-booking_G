"""Transactional vertical slice. Caller supplies a verified internal profile ID.

Every write locks the organization before reading its mutable domain data.
That conservative ordering also serializes permission and schedule updates.
PostgreSQL EXCLUDE is the independent backstop against overlapping bookings.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any, Iterator
from sqlalchemy import String, and_, cast, delete, exists, insert, or_, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from . import schema as m
from .pagination import InvalidCursor, id_page, booking_page
from .time_rules import (
    covers,
    eligible,
    free_starts,
    minute_bounds,
    utc,
    working_intervals,
    zone,
)


class CoreError(Exception):
    def __init__(self, status: int, code: str, *, offer: dict | None = None):
        super().__init__(code)
        self.status, self.code, self.offer = status, code, offer


def require(condition: bool, code: str = "invalid_input", status: int = 422) -> None:
    if not condition:
        raise CoreError(status, code)


def nonblank(value: str) -> str:
    require(isinstance(value, str) and bool(value.strip()) and "\x00" not in value)
    return value.strip()


def instant(value: datetime) -> datetime:
    try:
        return utc(value)
    except ValueError:
        raise CoreError(422, "invalid_timestamp") from None


def timezone(value: str):
    try:
        return zone(value)
    except ValueError:
        raise CoreError(422, "invalid_timezone") from None


def row(conn: Connection, statement) -> dict[str, Any] | None:
    found = conn.execute(statement).mappings().one_or_none()
    return dict(found) if found else None


def rows(conn: Connection, statement) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(statement).mappings()]


def ident(conn: Connection, table, **values) -> int:
    return conn.execute(
        insert(table).values(**values).returning(table.c.id)
    ).scalar_one()


def safe_booking(b: dict[str, Any]) -> dict[str, Any]:
    # No contact details in operation history, audit or notification intent.
    return {
        "id": b["id"],
        "organization_id": b["organization_id"],
        "staff_id": b["staff_id"],
        "service_id": b["service_id"],
        "status": b["status"],
        "version": b["version"],
        "starts_at": instant(b["starts_at"]).isoformat(),
        "ends_at": instant(b["ends_at"]).isoformat(),
    }


def public_booking(b: dict[str, Any]) -> dict[str, Any]:
    return {
        **safe_booking(b),
        "client_name": b["client_name"],
        "service_price_kopecks": b["service_price_kopecks"],
        "service_price_kopecks_text": str(b["service_price_kopecks"]),
        "service_duration_minutes": b["service_duration_minutes"],
    }


def fingerprint(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


class BookingCore:
    def __init__(self, engine: Engine):
        require(engine.dialect.name == "postgresql", "postgresql_required")
        self.engine = engine

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        try:
            with self.engine.begin() as c:
                yield c
        except InvalidCursor:
            raise CoreError(422, "invalid_cursor") from None
        except IntegrityError as exc:
            code = getattr(exc.orig, "sqlstate", None)
            if code == "23P01":
                raise CoreError(409, "overlap") from None
            if code in {"23505", "23503", "23514"}:
                raise CoreError(409, "constraint_conflict") from None
            raise

    def _actor(self, c, actor):
        require(type(actor) is int and actor > 0, "unauthenticated", 401)
        p = row(
            c,
            select(m.profiles)
            .where(m.profiles.c.id == actor)
            .with_for_update(read=True),
        )
        require(bool(p and p["is_active"]), "unauthenticated", 401)

    def _org(self, c, org, *, write=False, active=True):
        o = row(
            c,
            select(m.organizations)
            .where(m.organizations.c.id == org)
            .with_for_update(read=not write),
        )
        require(bool(o and (o["is_active"] or not active)), "not_found", 404)
        return o

    def _owner(self, c, actor, org):
        return bool(
            row(
                c,
                select(m.owners).where(
                    m.owners.c.organization_id == org,
                    m.owners.c.profile_id == actor,
                    m.owners.c.is_active,
                ),
            )
        )

    def _manage(self, c, actor, org):
        self._actor(c, actor)
        o = self._org(c, org, write=True)
        require(self._owner(c, actor, org), "forbidden", 403)
        return o

    def _staff(self, c, org, staff_id, active=True):
        s = row(
            c,
            select(m.staff).where(
                m.staff.c.organization_id == org, m.staff.c.id == staff_id
            ),
        )
        require(bool(s and (s["is_active"] or not active)), "not_found", 404)
        return s

    def _service(self, c, org, service_id):
        svc = row(
            c,
            select(m.services).where(
                m.services.c.organization_id == org,
                m.services.c.id == service_id,
                m.services.c.is_active,
            ),
        )
        require(svc is not None, "not_found", 404)
        return svc

    def _assignment(self, c, org, staff_id, service_id):
        self._staff(c, org, staff_id)
        svc = self._service(c, org, service_id)
        require(
            bool(
                row(
                    c,
                    select(m.assignments).where(
                        m.assignments.c.organization_id == org,
                        m.assignments.c.staff_id == staff_id,
                        m.assignments.c.service_id == service_id,
                        m.assignments.c.is_active,
                    ),
                )
            ),
            "not_found",
            404,
        )
        return svc

    def _audit(self, c, org, actor, action, object_id, values, now):
        c.execute(
            insert(m.audit).values(
                organization_id=org,
                actor_profile_id=actor,
                action=action,
                object_id=object_id,
                safe_values=values,
                created_at=now,
            )
        )

    def _bump_schedule(self, c, org, now):
        c.execute(
            update(m.org_settings)
            .where(m.org_settings.c.organization_id == org)
            .values(
                schedule_version=m.org_settings.c.schedule_version + 1, updated_at=now
            )
        )

    def _bump_offer(self, c, org, now):
        # A separate revision: bookings and scheduling do not invalidate a price quote.
        c.execute(
            update(m.org_settings)
            .where(m.org_settings.c.organization_id == org)
            .values(offer_version=m.org_settings.c.offer_version + 1, updated_at=now)
        )

    def _offer(self, c, actor, o, staff_id, service_id):
        org = o["id"]
        require(o["is_active"], "not_found", 404)
        staff = self._staff(c, org, staff_id)
        svc = self._assignment(c, org, staff_id, service_id)
        revision = c.execute(
            select(m.org_settings.c.offer_version).where(
                m.org_settings.c.organization_id == org
            )
        ).scalar_one()
        terms = {
            "organization_id": org,
            "organization_name": o["name"],
            "timezone": o["timezone"],
            "staff_id": staff_id,
            "staff_name": staff["display_name"],
            "service_id": service_id,
            "service_name": svc["name"],
            "duration_minutes": svc["duration_minutes"],
            "price_kopecks": str(svc["price_kopecks"]),
        }
        # This is an optimistic precondition, not an authorization credential.
        # All values are recomputed by the server under the organization lock.
        terms["token"] = fingerprint({"actor": actor, "revision": revision, **terms})
        return svc, terms

    def create_organization(self, actor: int, name: str, tz: str, now: datetime) -> int:
        now = instant(now)
        timezone(tz)
        name = nonblank(name)
        with self.transaction() as c:
            self._actor(c, actor)
            org = ident(
                c,
                m.organizations,
                name=name,
                timezone=tz,
                created_at=now,
                updated_at=now,
            )
            c.execute(
                insert(m.owners).values(
                    organization_id=org,
                    profile_id=actor,
                    is_primary=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            for table in (m.org_settings, m.notification_settings):
                c.execute(
                    insert(table).values(
                        organization_id=org, created_at=now, updated_at=now
                    )
                )
            self._audit(c, org, actor, "organization.created", org, {}, now)
            return org

    def create_staff(self, actor, org, name, now, profile_id=None):
        now = instant(now)
        with self.transaction() as c:
            self._manage(c, actor, org)
            if profile_id is not None:
                # The profile must have been established by a trusted server adapter.
                require(
                    bool(
                        row(
                            c,
                            select(m.profiles).where(
                                m.profiles.c.id == profile_id, m.profiles.c.is_active
                            ),
                        )
                    ),
                    "not_found",
                    404,
                )
            staff_id = ident(
                c,
                m.staff,
                organization_id=org,
                display_name=nonblank(name),
                profile_id=profile_id,
                created_at=now,
                updated_at=now,
            )
            self._audit(c, org, actor, "staff.created", staff_id, {}, now)
            return staff_id

    def create_service(self, actor, org, name, duration, price, now):
        now = instant(now)
        require(
            type(duration) is int
            and 0 < duration < 2**31
            and type(price) is int
            and 0 <= price < 2**63
        )
        with self.transaction() as c:
            self._manage(c, actor, org)
            service_id = ident(
                c,
                m.services,
                organization_id=org,
                name=nonblank(name),
                duration_minutes=duration,
                price_kopecks=price,
                created_at=now,
                updated_at=now,
            )
            self._audit(c, org, actor, "service.created", service_id, {}, now)
            return service_id

    def edit_service(
        self, actor, org, service_id, name, duration, price, is_active, now
    ):
        now = instant(now)
        require(
            type(duration) is int
            and 0 < duration < 2**31
            and type(price) is int
            and 0 <= price < 2**63
            and type(is_active) is bool
        )
        with self.transaction() as c:
            self._manage(c, actor, org)
            old = row(
                c,
                select(m.services).where(
                    m.services.c.organization_id == org, m.services.c.id == service_id
                ),
            )
            require(old is not None, "not_found", 404)
            c.execute(
                update(m.services)
                .where(m.services.c.id == service_id)
                .values(
                    name=nonblank(name),
                    duration_minutes=duration,
                    price_kopecks=price,
                    is_active=is_active,
                    updated_at=now,
                )
            )
            self._bump_schedule(c, org, now)
            self._bump_offer(c, org, now)
            self._audit(
                c,
                org,
                actor,
                "service.edited",
                service_id,
                {"is_active": is_active},
                now,
            )

    def edit_staff(self, actor, org, staff_id, name, is_active, now):
        now = instant(now)
        require(type(is_active) is bool)
        with self.transaction() as c:
            self._manage(c, actor, org)
            old = self._staff(c, org, staff_id, active=False)
            if old["is_active"] and not is_active:
                future = c.execute(
                    select(m.bookings.c.id)
                    .where(
                        m.bookings.c.organization_id == org,
                        m.bookings.c.staff_id == staff_id,
                        m.bookings.c.status == "confirmed",
                        m.bookings.c.ends_at > now,
                    )
                    .limit(1)
                ).first()
                require(future is None, "future_bookings_staff", 409)
                if old["profile_id"] is not None:
                    # Deactivation closes working membership; reactivation of the staff
                    # card never silently restores the member's authority.
                    c.execute(
                        update(m.employees)
                        .where(
                            m.employees.c.organization_id == org,
                            m.employees.c.profile_id == old["profile_id"],
                        )
                        .values(is_active=False, updated_at=now)
                    )
            c.execute(
                update(m.staff)
                .where(m.staff.c.id == staff_id)
                .values(
                    display_name=nonblank(name), is_active=is_active, updated_at=now
                )
            )
            self._bump_schedule(c, org, now)
            self._bump_offer(c, org, now)
            self._audit(
                c, org, actor, "staff.edited", staff_id, {"is_active": is_active}, now
            )

    def set_organization_active(self, actor, org, is_active, now):
        now = instant(now)
        require(type(is_active) is bool)
        with self.transaction() as c:
            self._actor(c, actor)
            old = self._org(c, org, write=True, active=False)
            require(self._owner(c, actor, org), "forbidden", 403)
            if old["is_active"] == is_active:
                return
            c.execute(
                update(m.organizations)
                .where(m.organizations.c.id == org)
                .values(is_active=is_active, updated_at=now)
            )
            self._bump_schedule(c, org, now)
            self._bump_offer(c, org, now)
            self._audit(
                c,
                org,
                actor,
                "organization.activity_changed",
                org,
                {"is_active": is_active},
                now,
            )

    def assign(self, actor, org, staff_id, service_id, now, *, is_active=True):
        now = instant(now)
        require(type(is_active) is bool)
        with self.transaction() as c:
            self._manage(c, actor, org)
            self._staff(c, org, staff_id)
            self._service(c, org, service_id)
            existing = row(
                c,
                select(m.assignments).where(
                    m.assignments.c.organization_id == org,
                    m.assignments.c.staff_id == staff_id,
                    m.assignments.c.service_id == service_id,
                ),
            )
            if existing and existing["is_active"] == is_active:
                return
            if not existing and not is_active:
                return
            if existing:
                c.execute(
                    update(m.assignments)
                    .where(
                        m.assignments.c.organization_id == org,
                        m.assignments.c.staff_id == staff_id,
                        m.assignments.c.service_id == service_id,
                    )
                    .values(is_active=is_active, updated_at=now)
                )
            else:
                c.execute(
                    insert(m.assignments).values(
                        organization_id=org,
                        staff_id=staff_id,
                        service_id=service_id,
                        is_active=is_active,
                        created_at=now,
                        updated_at=now,
                    )
                )
            self._bump_schedule(c, org, now)
            self._bump_offer(c, org, now)
            self._audit(
                c,
                org,
                actor,
                "service.assigned" if is_active else "service.unassigned",
                staff_id,
                {"service_id": service_id},
                now,
            )

    def _staff_membership(self, c, org, staff_id):
        """One membership per organization/profile; staff link is authoritative."""
        staff = self._staff(c, org, staff_id, active=False)
        profile = staff["profile_id"]
        member = None
        profile_active = False
        if profile is not None:
            profile_active = bool(
                c.execute(
                    select(m.profiles.c.is_active).where(m.profiles.c.id == profile)
                ).scalar_one_or_none()
            )
            member = row(
                c,
                select(
                    m.employees.c.id,
                    m.employees.c.is_active,
                    m.positions.c.is_active.label("position_active"),
                    m.positions.c.schedule_scope,
                )
                .join(
                    m.positions,
                    and_(
                        m.positions.c.organization_id == m.employees.c.organization_id,
                        m.positions.c.id == m.employees.c.position_id,
                    ),
                )
                .where(
                    m.employees.c.organization_id == org,
                    m.employees.c.profile_id == profile,
                ),
            )
        return staff, profile_active, member

    def staff_access(self, actor, org, staff_id):
        """Minimal owner-only view; never part of the public catalog."""
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org)
            require(self._owner(c, actor, org), "forbidden", 403)
            staff, profile_active, member = self._staff_membership(c, org, staff_id)
            profile = staff["profile_id"]
            eligible = staff["is_active"] and profile_active
            if profile is None:
                status = "unlinked"
            elif member is not None and not member["is_active"]:
                status = "revoked"
            elif not eligible:
                status = "unavailable"
            elif member is None:
                status = "not_granted"
            elif member["position_active"] and member["schedule_scope"] != "none":
                status = "active"
            else:
                status = "unavailable"
            return {
                "organization_id": org,
                "staff_id": staff_id,
                "staff_name": staff["display_name"],
                "profile_id": profile,
                "member_id": member["id"] if member is not None else None,
                "status": status,
                "can_grant": bool(eligible and member is None),
                # An inactive position must not resurrect access later. Allow
                # explicitly revoking its still-active membership as before.
                "can_revoke": bool(member is not None and member["is_active"]),
            }

    def grant_own_schedule(
        self, actor, org, staff_id, now, *, expected_profile_id=None
    ):
        """Explicit test-slice grant of own busy intervals only, not a production role editor."""
        now = instant(now)
        with self.transaction() as c:
            self._manage(c, actor, org)
            s, profile_active, existing = self._staff_membership(c, org, staff_id)
            profile = s["profile_id"]
            require(profile is not None, "profile_required")
            if expected_profile_id is not None:
                require(profile == expected_profile_id, "stale_staff_access", 409)
            require(bool(s["is_active"] and profile_active), "stale_staff_access", 409)
            # Do not silently overwrite an existing position or restore retired access.
            require(existing is None, "existing_membership_requires_review", 409)
            position = row(
                c,
                select(m.positions).where(
                    m.positions.c.organization_id == org,
                    m.positions.c.name == "Мастер (тестовый доступ)",
                    m.positions.c.is_active,
                    m.positions.c.schedule_scope == "own",
                ),
            )
            if position:
                # The narrow test grant must not inherit additional permissions
                # from a separately edited position sharing its reserved name.
                require(
                    c.execute(
                        select(m.permissions.c.permission)
                        .where(
                            m.permissions.c.organization_id == org,
                            m.permissions.c.position_id == position["id"],
                        )
                        .limit(1)
                    ).first()
                    is None,
                    "existing_membership_requires_review",
                    409,
                )
            role = (
                position["id"]
                if position
                else ident(
                    c,
                    m.positions,
                    organization_id=org,
                    name="Мастер (тестовый доступ)",
                    schedule_scope="own",
                    created_at=now,
                    updated_at=now,
                )
            )
            member = ident(
                c,
                m.employees,
                organization_id=org,
                profile_id=profile,
                position_id=role,
                created_at=now,
                updated_at=now,
            )
            self._audit(
                c,
                org,
                actor,
                "membership.granted",
                member,
                {"staff_id": staff_id, "profile_id": profile},
                now,
            )
            return member

    def revoke_access(self, actor, org, staff_id, profile_id, member_id, now):
        """Revoke only the exact organization/staff/profile/member tuple.

        The organization's write lock serializes grants, staff edits and
        revokes. Repeating an already completed revoke creates no audit row.
        No path restores a retired membership.
        """
        now = instant(now)
        with self.transaction() as c:
            self._manage(c, actor, org)
            staff, _, member = self._staff_membership(c, org, staff_id)
            require(
                staff["profile_id"] == profile_id
                and member is not None
                and member["id"] == member_id,
                "stale_staff_access",
                409,
            )
            if member["is_active"]:
                c.execute(
                    update(m.employees)
                    .where(
                        m.employees.c.organization_id == org,
                        m.employees.c.profile_id == profile_id,
                        m.employees.c.id == member_id,
                    )
                    .values(is_active=False, updated_at=now)
                )
                self._audit(
                    c,
                    org,
                    actor,
                    "membership.revoked",
                    member_id,
                    {"staff_id": staff_id, "profile_id": profile_id},
                    now,
                )

    def _working(self, c, org, staff_id, day, tz):
        regular = rows(
            c,
            select(m.schedule).where(
                m.schedule.c.organization_id == org,
                m.schedule.c.staff_id == staff_id,
                m.schedule.c.weekday == day.isoweekday(),
            ),
        )
        changes = rows(
            c,
            select(m.exceptions).where(
                m.exceptions.c.organization_id == org,
                m.exceptions.c.staff_id == staff_id,
                m.exceptions.c.local_date == day,
            ),
        )
        return working_intervals(
            day,
            tz,
            [(r["start_minute"], r["end_minute"]) for r in regular],
            [(r["kind"], r["start_minute"], r["end_minute"]) for r in changes],
        )

    def _protect_future(self, c, org, staff_id, tz, now, day=None):
        visits = rows(
            c,
            select(m.bookings).where(
                m.bookings.c.organization_id == org,
                m.bookings.c.staff_id == staff_id,
                m.bookings.c.status == "confirmed",
                m.bookings.c.ends_at > now,
            ),
        )
        cache = {}
        for b in visits:
            d = instant(b["starts_at"]).astimezone(tz).date()
            if day is not None and d != day:
                continue
            if d not in cache:
                cache[d] = self._working(c, org, staff_id, d, tz)
            require(
                covers(cache[d], b["starts_at"], b["ends_at"], tz),
                "schedule_conflict",
                409,
            )

    def _schedule_version(self, c, org, expected=None):
        version = c.execute(
            select(m.org_settings.c.schedule_version).where(
                m.org_settings.c.organization_id == org
            )
        ).scalar_one()
        if expected is not None:
            require(
                type(expected) is int and expected == version, "stale_schedule", 409
            )
        return version

    def get_schedule(self, actor, org, staff_id):
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org)
            self._staff(c, org, staff_id)
            require(self._owner(c, actor, org), "forbidden", 403)
            return {
                "version": self._schedule_version(c, org),
                "weekly": rows(
                    c,
                    select(
                        m.schedule.c.weekday,
                        m.schedule.c.start_minute,
                        m.schedule.c.end_minute,
                    )
                    .where(
                        m.schedule.c.organization_id == org,
                        m.schedule.c.staff_id == staff_id,
                    )
                    .order_by(m.schedule.c.weekday, m.schedule.c.start_minute),
                ),
            }

    def set_weekly(self, actor, org, staff_id, intervals, now, expected_version=None):
        now = instant(now)
        valid = []
        for weekday, a, b in intervals:
            require(type(weekday) is int and 1 <= weekday <= 7)
            try:
                minute_bounds(a, b)
            except ValueError:
                raise CoreError(422, "invalid_interval") from None
            valid.append((weekday, a, b))
        with self.transaction() as c:
            o = self._manage(c, actor, org)
            self._staff(c, org, staff_id)
            self._schedule_version(c, org, expected_version)
            c.execute(
                delete(m.schedule).where(
                    m.schedule.c.organization_id == org,
                    m.schedule.c.staff_id == staff_id,
                )
            )
            for weekday, a, b in valid:
                c.execute(
                    insert(m.schedule).values(
                        organization_id=org,
                        staff_id=staff_id,
                        weekday=weekday,
                        start_minute=a,
                        end_minute=b,
                        created_at=now,
                        updated_at=now,
                    )
                )
            self._protect_future(c, org, staff_id, timezone(o["timezone"]), now)
            self._bump_schedule(c, org, now)
            self._audit(c, org, actor, "schedule.changed", staff_id, {}, now)

    def get_exceptions(self, actor, org, staff_id, day):
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org)
            self._staff(c, org, staff_id)
            require(self._owner(c, actor, org), "forbidden", 403)
            return {
                "version": self._schedule_version(c, org),
                "changes": rows(
                    c,
                    select(
                        m.exceptions.c.kind,
                        m.exceptions.c.start_minute,
                        m.exceptions.c.end_minute,
                    )
                    .where(
                        m.exceptions.c.organization_id == org,
                        m.exceptions.c.staff_id == staff_id,
                        m.exceptions.c.local_date == day,
                    )
                    .order_by(m.exceptions.c.id),
                ),
            }

    def set_exceptions(
        self, actor, org, staff_id, day, changes, now, expected_version=None
    ):
        now = instant(now)
        require(type(day) is date)
        require(
            not any(k == "closed" for k, _, _ in changes)
            or list(changes) == [("closed", None, None)],
            "closed_conflict",
        )
        for kind, a, b in changes:
            require(kind in {"closed", "replace", "block"})
            if kind == "closed":
                require(a is None and b is None)
            else:
                try:
                    minute_bounds(a, b)
                except ValueError:
                    raise CoreError(422, "invalid_interval") from None
        with self.transaction() as c:
            o = self._manage(c, actor, org)
            self._staff(c, org, staff_id)
            self._schedule_version(c, org, expected_version)
            c.execute(
                delete(m.exceptions).where(
                    m.exceptions.c.organization_id == org,
                    m.exceptions.c.staff_id == staff_id,
                    m.exceptions.c.local_date == day,
                )
            )
            for kind, a, b in changes:
                c.execute(
                    insert(m.exceptions).values(
                        organization_id=org,
                        staff_id=staff_id,
                        local_date=day,
                        kind=kind,
                        start_minute=a,
                        end_minute=b,
                        created_at=now,
                        updated_at=now,
                    )
                )
            self._protect_future(c, org, staff_id, timezone(o["timezone"]), now, day)
            self._bump_schedule(c, org, now)
            self._audit(
                c,
                org,
                actor,
                "schedule.exception_changed",
                staff_id,
                {"date": day.isoformat()},
                now,
            )

    def change_timezone(self, actor, org, tz, now):
        now = instant(now)
        timezone(tz)
        with self.transaction() as c:
            old = self._manage(c, actor, org)
            if old["timezone"] == tz:
                return
            future = c.execute(
                select(m.bookings.c.id)
                .where(
                    m.bookings.c.organization_id == org,
                    m.bookings.c.status == "confirmed",
                    m.bookings.c.ends_at > now,
                )
                .limit(1)
            ).first()
            require(future is None, "future_bookings_timezone", 409)
            # Existing local schedules need explicit review; do not silently reinterpret them.
            for table in (m.schedule, m.exceptions):
                require(
                    c.execute(
                        select(table.c.id)
                        .where(table.c.organization_id == org)
                        .limit(1)
                    ).first()
                    is None,
                    "schedule_timezone_review",
                    409,
                )
            c.execute(
                update(m.organizations)
                .where(m.organizations.c.id == org)
                .values(timezone=tz, updated_at=now)
            )
            self._bump_schedule(c, org, now)
            self._bump_offer(c, org, now)
            self._audit(
                c,
                org,
                actor,
                "organization.timezone_changed",
                org,
                {"timezone": tz},
                now,
            )

    def list_organizations(self, actor, after=0, limit=50):
        self._page(after, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            values = rows(
                c,
                select(
                    m.organizations.c.id,
                    m.organizations.c.name,
                    m.organizations.c.timezone,
                    m.organizations.c.is_active,
                )
                .where(
                    or_(
                        m.organizations.c.is_active,
                        exists(
                            select(m.owners.c.organization_id).where(
                                m.owners.c.organization_id == m.organizations.c.id,
                                m.owners.c.profile_id == actor,
                                m.owners.c.is_active,
                            )
                        ),
                    ),
                    m.organizations.c.id > after,
                )
                .order_by(m.organizations.c.id)
                .limit(limit),
            )
            for o in values:
                o["is_owner"] = self._owner(c, actor, o["id"])
            return values

    def _organization_query(self, actor):
        ownership = exists(
            select(m.owners.c.organization_id).where(
                m.owners.c.organization_id == m.organizations.c.id,
                m.owners.c.profile_id == actor,
                m.owners.c.is_active,
            )
        )
        return select(
            m.organizations.c.id,
            m.organizations.c.name,
            m.organizations.c.timezone,
            m.organizations.c.is_active,
            ownership.label("is_owner"),
        ).where(or_(m.organizations.c.is_active, ownership))

    def organizations_page(self, actor, cursor, limit):
        self._page(0, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            return id_page(
                c,
                self._organization_query(actor),
                m.organizations.c.id,
                scope=f"organizations:{actor}",
                cursor=cursor,
                limit=limit,
            )

    def organization_info(self, actor, org):
        with self.transaction() as c:
            self._actor(c, actor)
            item = row(
                c, self._organization_query(actor).where(m.organizations.c.id == org)
            )
            require(item is not None, "not_found", 404)
            return item

    def catalog(self, actor, org):
        with self.transaction() as c:
            self._actor(c, actor)
            o = self._org(c, org, active=False)
            require(o["is_active"] or self._owner(c, actor, org), "not_found", 404)
            return {
                "staff": rows(
                    c,
                    select(m.staff.c.id, m.staff.c.display_name)
                    .where(m.staff.c.organization_id == org, m.staff.c.is_active)
                    .order_by(m.staff.c.id),
                ),
                "services": rows(
                    c,
                    select(
                        m.services.c.id,
                        m.services.c.name,
                        m.services.c.duration_minutes,
                        m.services.c.price_kopecks,
                        cast(m.services.c.price_kopecks, String).label(
                            "price_kopecks_text"
                        ),
                    )
                    .where(m.services.c.organization_id == org, m.services.c.is_active)
                    .order_by(m.services.c.id),
                ),
                "assignments": rows(
                    c,
                    select(m.assignments.c.staff_id, m.assignments.c.service_id)
                    .join(
                        m.staff,
                        and_(
                            m.staff.c.organization_id
                            == m.assignments.c.organization_id,
                            m.staff.c.id == m.assignments.c.staff_id,
                        ),
                    )
                    .join(
                        m.services,
                        and_(
                            m.services.c.organization_id
                            == m.assignments.c.organization_id,
                            m.services.c.id == m.assignments.c.service_id,
                        ),
                    )
                    .where(
                        m.assignments.c.organization_id == org,
                        m.assignments.c.is_active,
                        m.staff.c.is_active,
                        m.services.c.is_active,
                    ),
                ),
            }

    def _available_starts(
        self, c, o, staff_id, day, now, duration, exclude_booking=None
    ):
        tz = timezone(o["timezone"])
        if (
            not now.astimezone(tz).date()
            <= day
            <= now.astimezone(tz).date() + timedelta(days=30)
        ):
            return []
        work = self._working(c, o["id"], staff_id, day, tz)
        if not work:
            return []
        query = select(m.bookings.c.starts_at, m.bookings.c.ends_at).where(
            m.bookings.c.organization_id == o["id"],
            m.bookings.c.staff_id == staff_id,
            m.bookings.c.status != "cancelled",
            m.bookings.c.starts_at < work[-1][1],
            m.bookings.c.ends_at > work[0][0],
        )
        if exclude_booking is not None:
            query = query.where(m.bookings.c.id != exclude_booking)
        busy = rows(c, query)
        return free_starts(
            day, tz, now, duration, work, [(r["starts_at"], r["ends_at"]) for r in busy]
        )

    def availability_offer(self, actor, org, staff_id, service_id, day, now):
        now = instant(now)
        require(type(day) is date)
        with self.transaction() as c:
            self._actor(c, actor)
            o = self._org(c, org)
            svc, terms = self._offer(c, actor, o, staff_id, service_id)
            return {
                "offer": terms,
                "starts": self._available_starts(
                    c, o, staff_id, day, now, svc["duration_minutes"]
                ),
            }

    def reschedule_options(self, actor, org, bid, version, day, now):
        now = instant(now)
        require(type(day) is date and type(version) is int and version > 0)
        with self.transaction() as c:
            self._actor(c, actor)
            o = self._org(c, org)
            b = self._booking(c, org, bid)
            owner = self._owner(c, actor, org)
            require(owner or b["client_profile_id"] == actor, "not_found", 404)
            require(b["version"] == version, "stale_version", 409)
            require(b["status"] == "confirmed", "booking_not_confirmed", 409)
            old_start = instant(b["starts_at"])
            require(
                old_start > now and (owner or old_start >= now + timedelta(hours=1)),
                "cancellation_window",
                409,
            )
            # Current assignment must still be valid, but the incumbent booking's
            # price and duration are immutable snapshots, not today's catalogue.
            self._assignment(c, org, b["staff_id"], b["service_id"])
            return {
                "booking_id": bid,
                "version": version,
                "staff_id": b["staff_id"],
                "service_id": b["service_id"],
                "price_kopecks": str(b["service_price_kopecks"]),
                "duration_minutes": b["service_duration_minutes"],
                "starts": self._available_starts(
                    c,
                    o,
                    b["staff_id"],
                    day,
                    now,
                    b["service_duration_minutes"],
                    exclude_booking=bid,
                ),
            }

    def availability(self, actor, org, staff_id, service_id, day, now):
        return self.availability_offer(actor, org, staff_id, service_id, day, now)[
            "starts"
        ]

    def offer_for(self, actor, org, staff_id, service_id):
        with self.transaction() as c:
            self._actor(c, actor)
            o = self._org(c, org)
            return self._offer(c, actor, o, staff_id, service_id)[1]

    def _validate_slot(self, c, o, staff_id, start, duration, now):
        tz = timezone(o["timezone"])
        require(eligible(start, now, tz), "outside_booking_window", 409)
        require(0 < duration <= 1500, "outside_schedule", 409)
        end = start + timedelta(minutes=duration)
        day = start.astimezone(tz).date()
        require(
            covers(self._working(c, o["id"], staff_id, day, tz), start, end, tz),
            "outside_schedule",
            409,
        )
        return end

    def _op(self, c, org, actor, key, fp):
        require(
            isinstance(key, str) and 0 < len(key) <= 128 and key == key.strip(),
            "invalid_operation_id",
        )
        previous = row(
            c,
            select(m.operations).where(
                m.operations.c.organization_id == org,
                m.operations.c.actor_profile_id == actor,
                m.operations.c.operation_id == key,
            ),
        )
        if previous:
            require(previous["fingerprint"] == fp, "operation_conflict", 409)
        return previous

    def _record(self, c, org, actor, key, fp, booking, kind, old, now, notify=False):
        b = booking
        c.execute(
            insert(m.operations).values(
                organization_id=org,
                actor_profile_id=actor,
                operation_id=key,
                fingerprint=fp,
                booking_id=b["id"],
                created_at=now,
            )
        )
        after = safe_booking(b)
        c.execute(
            insert(m.history).values(
                organization_id=org,
                booking_id=b["id"],
                actor_profile_id=actor,
                version=b["version"],
                kind=kind,
                before=safe_booking(old) if old else None,
                after=after,
                created_at=now,
            )
        )
        self._audit(
            c, org, actor, "booking." + kind, b["id"], {"version": b["version"]}, now
        )
        if notify and b["client_profile_id"] is not None:
            c.execute(
                insert(m.outbox).values(
                    organization_id=org,
                    booking_id=b["id"],
                    booking_version=b["version"],
                    recipient_profile_id=b["client_profile_id"],
                    kind=kind,
                    due_at=now,
                    created_at=now,
                )
            )
        # Supersede all pending reminder plans from prior booking versions.
        # This is an intent table, not a delivery worker; nothing is sent.
        c.execute(
            update(m.outbox)
            .where(
                m.outbox.c.booking_id == b["id"],
                m.outbox.c.kind.like("reminder_%"),
                m.outbox.c.booking_version < b["version"],
            )
            .values(superseded=True)
        )
        if b["status"] == "confirmed" and b["client_profile_id"] is not None:
            settings = row(
                c,
                select(m.notification_settings).where(
                    m.notification_settings.c.organization_id == org
                ),
            )
            for minutes in settings["reminder_minutes"] if settings["enabled"] else ():
                due = instant(b["starts_at"]) - timedelta(minutes=minutes)
                if due > now:
                    c.execute(
                        insert(m.outbox).values(
                            organization_id=org,
                            booking_id=b["id"],
                            booking_version=b["version"],
                            recipient_profile_id=b["client_profile_id"],
                            kind=f"reminder_{minutes}",
                            due_at=due,
                            created_at=now,
                        )
                    )
        self._bump_schedule(c, org, now)

    def _booking(self, c, org, bid):
        b = row(
            c,
            select(m.bookings).where(
                m.bookings.c.organization_id == org, m.bookings.c.id == bid
            ),
        )
        require(b is not None, "not_found", 404)
        return b

    def create_booking(
        self,
        actor,
        org,
        staff_id,
        service_id,
        start,
        name,
        phone,
        key,
        now,
        *,
        offer_token,
    ):
        start, now = instant(start), instant(now)
        name = nonblank(name)
        require(
            isinstance(offer_token, str)
            and len(offer_token) == 64
            and all(ch in "0123456789abcdef" for ch in offer_token),
            "invalid_offer",
        )
        require(phone is None or (isinstance(phone, str) and "\x00" not in phone))
        phone = phone.strip() or None if phone is not None else None
        fp = fingerprint(
            {
                "kind": "create",
                "staff": staff_id,
                "service": service_id,
                "start": start.isoformat(),
                "name": name,
                "phone": phone,
                "offer": offer_token,
            }
        )
        with self.transaction() as c:
            self._actor(c, actor)
            o = self._org(c, org, write=True, active=False)
            prev = self._op(c, org, actor, key, fp)
            if prev:
                b = self._booking(c, org, prev["booking_id"])
                require(b["client_profile_id"] == actor, "not_found", 404)
                return {**public_booking(b), "replayed": True}
            try:
                svc, offer = self._offer(c, actor, o, staff_id, service_id)
            except CoreError as exc:
                if exc.code == "not_found":
                    raise CoreError(409, "offer_unavailable") from None
                raise
            if offer["token"] != offer_token:
                raise CoreError(409, "offer_changed", offer=offer)
            end = self._validate_slot(
                c, o, staff_id, start, svc["duration_minutes"], now
            )
            card = row(
                c,
                select(m.cards).where(
                    m.cards.c.organization_id == org, m.cards.c.profile_id == actor
                ),
            )
            card_id = (
                card["id"]
                if card
                else ident(
                    c,
                    m.cards,
                    organization_id=org,
                    profile_id=actor,
                    display_name=name,
                    phone=phone,
                    created_at=now,
                    updated_at=now,
                )
            )
            # Existing card contact data is not overwritten by an unrelated booking.
            b_id = ident(
                c,
                m.bookings,
                organization_id=org,
                staff_id=staff_id,
                service_id=service_id,
                client_profile_id=actor,
                client_card_id=card_id,
                starts_at=start,
                ends_at=end,
                organization_timezone=o["timezone"],
                client_name=name,
                client_phone=phone,
                service_duration_minutes=svc["duration_minutes"],
                service_price_kopecks=svc["price_kopecks"],
                created_at=now,
                updated_at=now,
            )
            b = self._booking(c, org, b_id)
            self._record(c, org, actor, key, fp, b, "created", None, now, notify=True)
            return {**public_booking(b), "replayed": False}

    def _mutate(self, actor, org, bid, version, key, now, new_start=None):
        now = instant(now)
        require(type(version) is int and version > 0)
        start = instant(new_start) if new_start is not None else None
        kind = "rescheduled" if start is not None else "cancelled"
        fp = fingerprint(
            {
                "kind": kind,
                "booking_id": bid,
                "version": version,
                "start": start.isoformat() if start else None,
            }
        )
        with self.transaction() as c:
            self._actor(c, actor)
            o = self._org(c, org, write=True, active=False)
            b = self._booking(c, org, bid)
            owner = self._owner(c, actor, org)
            require(owner or b["client_profile_id"] == actor, "not_found", 404)
            prev = self._op(c, org, actor, key, fp)
            if prev:
                require(prev["booking_id"] == bid, "operation_conflict", 409)
                return {**public_booking(b), "replayed": True}
            require(b["version"] == version, "stale_version", 409)
            require(version < 2**31 - 1, "version_exhausted", 409)
            require(now >= instant(b["updated_at"]), "stale_clock", 409)
            require(b["status"] == "confirmed", "booking_not_confirmed", 409)
            old_start = instant(b["starts_at"])
            require(
                old_start > now and (owner or old_start >= now + timedelta(hours=1)),
                "cancellation_window",
                409,
            )
            if start is not None and start == old_start:
                c.execute(
                    insert(m.operations).values(
                        organization_id=org,
                        actor_profile_id=actor,
                        operation_id=key,
                        fingerprint=fp,
                        booking_id=bid,
                        created_at=now,
                    )
                )
                return {**public_booking(b), "replayed": False}
            if start is not None:
                require(o["is_active"], "not_found", 404)
                self._assignment(c, org, b["staff_id"], b["service_id"])
                end = self._validate_slot(
                    c, o, b["staff_id"], start, b["service_duration_minutes"], now
                )
                values = {
                    "starts_at": start,
                    "ends_at": end,
                    "organization_timezone": o["timezone"],
                }
            else:
                values = {"status": "cancelled", "cancelled_at": now}
            c.execute(
                update(m.bookings)
                .where(
                    m.bookings.c.organization_id == org,
                    m.bookings.c.id == bid,
                    m.bookings.c.version == version,
                )
                .values(**values, version=version + 1, updated_at=now)
            )
            result = self._booking(c, org, bid)
            self._record(c, org, actor, key, fp, result, kind, b, now, notify=owner)
            return {**public_booking(result), "replayed": False}

    def reschedule(self, actor, org, bid, version, start, key, now):
        return self._mutate(
            actor, org, bid, version, key, now, new_start=instant(start)
        )

    def cancel(self, actor, org, bid, version, key, now):
        return self._mutate(actor, org, bid, version, key, now)

    @staticmethod
    def _page(after, limit):
        require(
            type(after) is int
            and after >= 0
            and type(limit) is int
            and 1 <= limit <= 100,
            "invalid_page",
        )

    def my_bookings(self, actor, after=0, limit=50):
        self._page(after, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            return [
                public_booking(b)
                for b in rows(
                    c,
                    select(m.bookings)
                    .where(
                        m.bookings.c.client_profile_id == actor, m.bookings.c.id > after
                    )
                    .order_by(m.bookings.c.id)
                    .limit(limit),
                )
            ]

    def my_bookings_page(self, actor, now, view, cursor, limit):
        self._page(0, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            page = booking_page(
                c,
                select(m.bookings).where(m.bookings.c.client_profile_id == actor),
                m.bookings,
                scope=f"mine:{actor}:{view}",
                cursor=cursor,
                limit=limit,
                now=now,
                view=view,
            )
            page["items"] = [public_booking(b) for b in page["items"]]
            return page

    def _calendar_scope(self, c, actor, org, staff_id):
        if self._owner(c, actor, org):
            return staff_id, True, True
        member = row(
            c,
            select(m.employees.c.position_id, m.positions.c.schedule_scope)
            .join(
                m.positions,
                and_(
                    m.positions.c.organization_id == m.employees.c.organization_id,
                    m.positions.c.id == m.employees.c.position_id,
                ),
            )
            .where(
                m.employees.c.organization_id == org,
                m.employees.c.profile_id == actor,
                m.employees.c.is_active,
                m.positions.c.is_active,
            ),
        )
        require(bool(member and member["schedule_scope"] != "none"), "forbidden", 403)
        if member["schedule_scope"] == "own":
            linked = row(
                c,
                select(m.staff.c.id).where(
                    m.staff.c.organization_id == org,
                    m.staff.c.profile_id == actor,
                    m.staff.c.is_active,
                ),
            )
            require(
                bool(linked and (staff_id is None or staff_id == linked["id"])),
                "forbidden",
                403,
            )
            staff_id = linked["id"]
        perms = set(
            c.execute(
                select(m.permissions.c.permission).where(
                    m.permissions.c.organization_id == org,
                    m.permissions.c.position_id == member["position_id"],
                )
            ).scalars()
        )
        return (
            staff_id,
            "clients.view" in perms,
            "clients.view" in perms and "services.view" in perms,
        )

    def calendar(self, actor, org, staff_id=None, after=0, limit=50):
        self._page(after, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org, active=False)
            scope, clients, services = self._calendar_scope(c, actor, org, staff_id)
            query = select(m.bookings).where(
                m.bookings.c.organization_id == org, m.bookings.c.id > after
            )
            if scope is not None:
                query = query.where(m.bookings.c.staff_id == scope)
            return [
                self._calendar_item(b, clients, services)
                for b in rows(c, query.order_by(m.bookings.c.id).limit(limit))
            ]

    @staticmethod
    def _calendar_item(b, clients, services):
        if clients and services:
            return public_booking(b)
        item = {
            "id": b["id"],
            "starts_at": instant(b["starts_at"]).isoformat(),
            "ends_at": instant(b["ends_at"]).isoformat(),
            "status": b["status"],
            "version": b["version"],
            "label": b["client_name"] if clients else "Занято",
        }
        if services:
            item["service_id"] = b["service_id"]
        return item

    def calendar_page(self, actor, org, staff_id, now, view, cursor, limit):
        self._page(0, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org, active=False)
            scope, clients, services = self._calendar_scope(c, actor, org, staff_id)
            query = select(m.bookings).where(m.bookings.c.organization_id == org)
            if scope is not None:
                query = query.where(m.bookings.c.staff_id == scope)
            page = booking_page(
                c,
                query,
                m.bookings,
                scope=f"calendar:{actor}:{org}:{scope}:{int(clients)}:{int(services)}:{view}",
                cursor=cursor,
                limit=limit,
                now=now,
                view=view,
            )
            page["items"] = [
                self._calendar_item(b, clients, services) for b in page["items"]
            ]
            return page

    def client_cards_page(self, actor, org, cursor, limit):
        self._page(0, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org)
            require(self._owner(c, actor, org), "forbidden", 403)
            query = select(m.cards.c.id, m.cards.c.display_name, m.cards.c.phone).where(
                m.cards.c.organization_id == org
            )
            return id_page(
                c,
                query,
                m.cards.c.id,
                scope=f"cards:{actor}:{org}",
                cursor=cursor,
                limit=limit,
            )

    def client_cards(self, actor, org, after=0, limit=50):
        self._page(after, limit)
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org)
            require(self._owner(c, actor, org), "forbidden", 403)
            return rows(
                c,
                select(m.cards.c.id, m.cards.c.display_name, m.cards.c.phone)
                .where(m.cards.c.organization_id == org, m.cards.c.id > after)
                .order_by(m.cards.c.id)
                .limit(limit),
            )

    def booking_history(self, actor, org, bid):
        with self.transaction() as c:
            self._actor(c, actor)
            self._org(c, org, active=False)
            b = self._booking(c, org, bid)
            require(
                self._owner(c, actor, org) or b["client_profile_id"] == actor,
                "not_found",
                404,
            )
            return rows(
                c,
                select(
                    m.history.c.version,
                    m.history.c.kind,
                    m.history.c.before,
                    m.history.c.after,
                    m.history.c.created_at,
                )
                .where(
                    m.history.c.organization_id == org, m.history.c.booking_id == bid
                )
                .order_by(m.history.c.version),
            )
