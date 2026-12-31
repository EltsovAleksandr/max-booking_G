"""Explicit synthetic variants; not mounted in the live or preview HTTP API."""

from __future__ import annotations

from datetime import datetime
from sqlalchemy import select, insert, update, delete, text
from backend.booking_core import schema as m
from backend.booking_core.service import (
    BookingCore,
    ident,
    row,
    require,
    instant,
    nonblank,
    fingerprint,
    public_booking,
)
from experiments.postgres213.guard import target, MIGRATOR, engine


class VariantCore(BookingCore):
    """The existing core, extended only inside the isolated lab."""

    def __init__(self, app_engine):
        expected, _ = target("tp213_app")
        if getattr(app_engine, "_tp213_target", None) != expected:
            raise ValueError(
                "Variant operations require a guarded registered application engine"
            )
        super().__init__(app_engine)

    def create_guest_card(self, actor, org, name, now):
        now = instant(now)
        with self.transaction() as c:
            self._manage(c, actor, org)
            card = ident(
                c,
                m.cards,
                organization_id=org,
                display_name=nonblank(name),
                profile_id=None,
                phone=None,
                created_at=now,
                updated_at=now,
            )
            self._audit(c, org, actor, "guest.card_created", card, {}, now)
            return card

    def create_guest_booking(
        self, actor, org, staff_id, service_id, card_id, start, key, now, *, offer_token
    ):
        now, start = instant(now), instant(start)
        fp = fingerprint(
            dict(
                kind="guest",
                staff=staff_id,
                service=service_id,
                card=card_id,
                start=start.isoformat(),
                offer=offer_token,
            )
        )
        with self.transaction() as c:
            self._actor(c, actor)
            o = self._org(c, org, write=True, active=False)
            require(self._owner(c, actor, org), "forbidden", 403)
            prev = self._op(c, org, actor, key, fp)
            if prev:
                b = self._booking(c, org, prev["booking_id"])
                return {**public_booking(b), "replayed": True}
            card = row(
                c,
                select(m.cards).where(
                    m.cards.c.organization_id == org, m.cards.c.id == card_id
                ),
            )
            require(
                card is not None and card["profile_id"] is None,
                "guest_card_required",
                409,
            )
            svc, offer = self._offer(c, actor, o, staff_id, service_id)
            require(offer_token == offer["token"], "offer_changed", 409)
            end = self._validate_slot(
                c, o, staff_id, start, svc["duration_minutes"], now
            )
            bid = ident(
                c,
                m.bookings,
                organization_id=org,
                staff_id=staff_id,
                service_id=service_id,
                client_profile_id=None,
                client_card_id=card_id,
                starts_at=start,
                ends_at=end,
                organization_timezone=o["timezone"],
                client_name=card["display_name"],
                client_phone=card["phone"],
                service_duration_minutes=svc["duration_minutes"],
                service_price_kopecks=svc["price_kopecks"],
                created_at=now,
                updated_at=now,
            )
            b = self._booking(c, org, bid)
            self._record(c, org, actor, key, fp, b, "created", None, now)
            return {**public_booking(b), "replayed": False}

    def transfer_primary(self, actor, org, expected_primary, new_primary, now):
        """One proposed atomic transfer: retire old primary, retain other owners.

        Reauthentication/MFA and product workflow remain outside the experiment.
        """
        now = instant(now)
        require(
            actor == expected_primary and new_primary != actor, "invalid_transfer", 409
        )
        with self.transaction() as c:
            # Lock profiles in deterministic order before the organization.
            for profile in sorted((actor, new_primary)):
                self._actor(c, profile)
            self._org(c, org, write=True)
            actual = c.execute(
                select(m.owners.c.profile_id).where(
                    m.owners.c.organization_id == org,
                    m.owners.c.is_primary,
                    m.owners.c.is_active,
                )
            ).scalar_one_or_none()
            require(actual == expected_primary, "stale_owner", 409)
            c.execute(
                update(m.owners)
                .where(
                    m.owners.c.organization_id == org, m.owners.c.profile_id == actor
                )
                .values(is_primary=False, is_active=False, updated_at=now)
            )
            existing = row(
                c,
                select(m.owners).where(
                    m.owners.c.organization_id == org,
                    m.owners.c.profile_id == new_primary,
                ),
            )
            if existing:
                c.execute(
                    update(m.owners)
                    .where(
                        m.owners.c.organization_id == org,
                        m.owners.c.profile_id == new_primary,
                    )
                    .values(is_primary=True, is_active=True, updated_at=now)
                )
            else:
                c.execute(
                    insert(m.owners).values(
                        organization_id=org,
                        profile_id=new_primary,
                        is_primary=True,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                )
            self._audit(
                c,
                org,
                actor,
                "organization.owner_transferred",
                org,
                {"previous_profile_id": actor, "new_profile_id": new_primary},
                now,
            )


def delete_profile_variant(
    profile: int, now: datetime, *, contact_mode: str, env=None, fail_after_unlink=False
):
    """Offline, explicit test-only hard delete; no default policy/HTTP route.

    'redact' removes contacts from affected business snapshots; 'retain'
    demonstrates conditional business retention without selecting legal basis
    or period. Only registered disposable test namespace, migrator used deliberately
    to test proposed cleanup without granting ordinary app UPDATE on audit/history.
    """
    now = instant(now)
    require(contact_mode in ("redact", "retain"), "explicit_contact_policy_required")
    t, _ = target(MIGRATOR, env)
    eng = engine(MIGRATOR, env, disposable=True)
    s = f'"{t.schema}"'
    try:
        with eng.begin() as c:
            require(
                row(
                    c,
                    select(m.profiles)
                    .where(m.profiles.c.id == profile)
                    .with_for_update(),
                )
                is not None,
                "not_found",
                404,
            )
            # Administrative offline experiment; no concurrent production writes.
            # Lock all related organizations and verify active primary ownership.
            orgs = set()
            for table, column in [
                (m.owners, m.owners.c.profile_id),
                (m.employees, m.employees.c.profile_id),
                (m.staff, m.staff.c.profile_id),
                (m.cards, m.cards.c.profile_id),
                (m.bookings, m.bookings.c.client_profile_id),
                (m.history, m.history.c.actor_profile_id),
                (m.audit, m.audit.c.actor_profile_id),
                (m.operations, m.operations.c.actor_profile_id),
                (m.outbox, m.outbox.c.recipient_profile_id),
            ]:
                orgs.update(
                    c.execute(
                        select(table.c.organization_id).where(column == profile)
                    ).scalars()
                )
            for org in sorted(orgs):
                c.execute(
                    select(m.organizations.c.id)
                    .where(m.organizations.c.id == org)
                    .with_for_update()
                ).scalar_one()
            active_primary = c.execute(
                select(m.owners.c.organization_id)
                .join(
                    m.organizations, m.owners.c.organization_id == m.organizations.c.id
                )
                .where(
                    m.owners.c.profile_id == profile,
                    m.owners.c.is_primary,
                    m.owners.c.is_active,
                    m.organizations.c.is_active,
                )
            ).first()
            require(
                active_primary is None, "primary_owner_requires_transfer_or_close", 409
            )
            # Retire the verified identity before unlinking its last sign-in;
            # block trigger revokes sessions/approved QR atomically.
            c.execute(
                update(m.profiles)
                .where(m.profiles.c.id == profile)
                .values(is_active=False, updated_at=now)
            )
            book_values = {"client_profile_id": None}
            card_values = {"profile_id": None, "updated_at": now}
            if contact_mode == "redact":
                book_values.update(client_name="Удалённый профиль", client_phone=None)
                card_values.update(display_name="Удалённый профиль", phone=None)
            c.execute(
                update(m.bookings)
                .where(m.bookings.c.client_profile_id == profile)
                .values(**book_values)
            )
            c.execute(
                update(m.cards)
                .where(m.cards.c.profile_id == profile)
                .values(**card_values)
            )
            c.execute(
                update(m.staff)
                .where(m.staff.c.profile_id == profile)
                .values(profile_id=None, updated_at=now)
            )
            if fail_after_unlink:
                raise RuntimeError("Synthetic failure after unlink")
            # Not a delivery worker; prevent accidental delivery to a deleted profile.
            c.execute(
                delete(m.outbox).where(m.outbox.c.recipient_profile_id == profile)
            )
            c.execute(
                delete(m.operations).where(m.operations.c.actor_profile_id == profile)
            )
            c.execute(
                update(m.history)
                .where(m.history.c.actor_profile_id == profile)
                .values(actor_profile_id=None)
            )
            c.execute(
                update(m.audit)
                .where(m.audit.c.actor_profile_id == profile)
                .values(actor_profile_id=None)
            )
            c.execute(delete(m.employees).where(m.employees.c.profile_id == profile))
            c.execute(delete(m.owners).where(m.owners.c.profile_id == profile))
            # The security tables have explicit dependencies introduced at p213_04.
            # Actual deletion here tests only synthetic profiles on head.
            c.execute(
                text(
                    f"DELETE FROM {s}.login_requests WHERE profile_id=:p OR approved_profile_id=:p"
                ),
                {"p": profile},
            )
            c.execute(
                text(f"DELETE FROM {s}.login_events WHERE profile_id=:p"),
                {"p": profile},
            )
            c.execute(
                text(
                    f"UPDATE {s}.calendar_subscription_handles SET revoked_at=greatest(:now,issued_at) WHERE profile_id=:p AND revoked_at IS NULL"
                ),
                {"now": now, "p": profile},
            )
            c.execute(delete(m.channels).where(m.channels.c.profile_id == profile))
            c.execute(delete(m.profiles).where(m.profiles.c.id == profile))
            for org in sorted(orgs):
                c.execute(
                    insert(m.audit).values(
                        organization_id=org,
                        actor_profile_id=None,
                        action="profile.deleted_variant",
                        object_id=profile,
                        safe_values={"contact_mode": contact_mode},
                        created_at=now,
                    )
                )
    finally:
        eng.dispose()
