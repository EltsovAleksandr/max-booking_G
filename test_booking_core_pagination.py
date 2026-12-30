"""Actual PostgreSQL keyset tests with 51, 100 and 1000 synthetic rows."""

import os
import unittest
from datetime import UTC, datetime, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import insert, update
from backend.booking_core.api import create_app
from backend.booking_core.audit_database import create_test_schema
from backend.booking_core.service import BookingCore, ident
from backend.booking_core import schema as m

NOW = datetime(2027, 1, 1, tzinfo=UTC)


@unittest.skipUnless(
    os.getenv("BOOKING_CORE_TESTS") == "1", "explicit PG core tests disabled"
)
class PaginationPGTest(unittest.TestCase):
    def exercise(self, n):
        engine, schema = create_test_schema()
        try:
            core = BookingCore(engine)
            with engine.begin() as c:
                owner, customer, master, other = [
                    ident(c, m.profiles, display_name=x)
                    for x in ("Owner", "Customer", "Master", "Other")
                ]
            org = core.create_organization(owner, "Synthetic", "UTC", NOW)
            staff = core.create_staff(owner, org, "Master", NOW, master)
            member = core.grant_own_schedule(owner, org, staff, NOW)
            service = core.create_service(owner, org, "Service", 15, 0, NOW)
            core.assign(owner, org, staff, service, NOW)
            with engine.begin() as c:
                # A fixture deliberately out of date order, with exactly n rows
                # in each list. Only synthetic data in the new test schema.
                extras = (
                    c.execute(
                        insert(m.profiles).returning(m.profiles.c.id),
                        [{"display_name": f"Client {i}"} for i in range(n - 1)],
                    )
                    .scalars()
                    .all()
                )
                card = ident(
                    c,
                    m.cards,
                    organization_id=org,
                    profile_id=customer,
                    display_name="Customer",
                )
                c.execute(
                    insert(m.cards),
                    [
                        {
                            "organization_id": org,
                            "profile_id": a,
                            "display_name": f"Card {i}",
                        }
                        for i, a in enumerate(extras)
                    ],
                )
                c.execute(
                    insert(m.organizations),
                    [
                        {"name": f"Organization {i}", "timezone": "UTC"}
                        for i in range(n - 1)
                    ],
                )
                future = NOW + timedelta(days=1)
                # n-1 cancelled records before one active record by id; starts
                # intentionally inverted. Distinct UTC intervals support later
                # conversion to n active events without violating EXCLUDE.
                data = []
                for i in range(n):
                    start = future + timedelta(minutes=15 * (n - i))
                    cancelled = i < n - 1
                    data.append(
                        dict(
                            organization_id=org,
                            staff_id=staff,
                            service_id=service,
                            client_profile_id=customer,
                            client_card_id=card,
                            client_name="Synthetic",
                            starts_at=start,
                            ends_at=start + timedelta(minutes=15),
                            organization_timezone="UTC",
                            service_duration_minutes=15,
                            service_price_kopecks=0,
                            status="cancelled" if cancelled else "confirmed",
                            cancelled_at=NOW if cancelled else None,
                        )
                    )
                c.execute(insert(m.bookings), data)
            app = create_app(
                core,
                {
                    "owner": owner,
                    "customer": customer,
                    "master": master,
                    "other": other,
                }.get,
                lambda: NOW,
                enabled=True,
            )
            with TestClient(app) as client:

                def get(path, who, **params):
                    response = client.get(
                        "/api/v2/" + path,
                        params=params,
                        headers={"Authorization": "Bearer " + who},
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()

                def walk(path, who, expected, *, view=None):
                    cursor = None
                    items = []
                    pages = 0
                    while True:
                        params = {"limit": 50}
                        if cursor:
                            params["cursor"] = cursor
                        if view:
                            params["view"] = view
                        page = get(path, who, **params)
                        self.assertLessEqual(len(page["items"]), 50)
                        items.extend(page["items"])
                        pages += 1
                        cursor = page["next_cursor"]
                        if cursor is None:
                            break
                        self.assertLessEqual(pages, 21)
                    self.assertEqual(len(items), expected)
                    self.assertEqual(len({x["id"] for x in items}), expected)
                    return items

                base = f"organizations/{org}"
                for path, who in (
                    ("me/bookings", "customer"),
                    (base + "/calendar", "owner"),
                    (base + "/calendar", "master"),
                ):
                    upcoming = walk(path, who, 1, view="upcoming")
                    self.assertEqual(upcoming[0]["status"], "confirmed")
                    history = walk(path, who, n - 1, view="history")
                    self.assertEqual(
                        [x["starts_at"] for x in history],
                        sorted((x["starts_at"] for x in history), reverse=True),
                    )
                    self.assertTrue(all(x["status"] == "cancelled" for x in history))
                    if who == "master":
                        self.assertTrue(
                            all(
                                "client_name" not in x and x["label"] == "Занято"
                                for x in history
                            )
                        )
                self.assertEqual(len(walk("organizations", "customer", n)), n)
                self.assertEqual(len(walk(base + "/clients", "owner", n)), n)
                with engine.begin() as c:
                    c.execute(
                        update(m.bookings)
                        .where(m.bookings.c.organization_id == org)
                        .values(status="confirmed", cancelled_at=None)
                    )
                for path, who in (
                    ("me/bookings", "customer"),
                    (base + "/calendar", "owner"),
                    (base + "/calendar", "master"),
                ):
                    upcoming = walk(path, who, n, view="upcoming")
                    self.assertEqual(
                        [x["starts_at"] for x in upcoming],
                        sorted(x["starts_at"] for x in upcoming),
                    )
                    self.assertEqual(walk(path, who, 0, view="history"), [])
                # Equal timestamps are disambiguated by id, and a past
                # confirmed event belongs in history too.
                with engine.begin() as c:
                    tie = NOW - timedelta(days=1)
                    history_ids = []
                    for status in ("cancelled", "cancelled", "confirmed"):
                        history_ids.append(
                            ident(
                                c,
                                m.bookings,
                                organization_id=org,
                                staff_id=staff,
                                service_id=service,
                                client_profile_id=customer,
                                client_card_id=card,
                                client_name="Synthetic history",
                                starts_at=tie,
                                ends_at=tie + timedelta(minutes=15),
                                organization_timezone="UTC",
                                service_duration_minutes=15,
                                service_price_kopecks=0,
                                status=status,
                                cancelled_at=NOW if status == "cancelled" else None,
                            )
                        )
                equal = []
                cursor = None
                while True:
                    params = {"view": "history", "limit": 1}
                    if cursor:
                        params["cursor"] = cursor
                    page = get("me/bookings", "customer", **params)
                    equal.extend(x["id"] for x in page["items"])
                    cursor = page["next_cursor"]
                    if cursor is None:
                        break
                self.assertEqual(equal, list(reversed(history_ids)))
                # A cursor is only positioning: revoked or cross-actor access
                # still has to pass current server authorization.
                cursor = get(base + "/calendar", "master", view="upcoming", limit=50)[
                    "next_cursor"
                ]
                self.assertIsNotNone(cursor)
                core.revoke_access(owner, org, staff, master, member, NOW)
                self.assertEqual(
                    client.get(
                        "/api/v2/" + base + "/calendar",
                        params={"cursor": cursor},
                        headers={"Authorization": "Bearer master"},
                    ).status_code,
                    403,
                )
                other_cursor = get(
                    "me/bookings", "customer", view="upcoming", limit=50
                )["next_cursor"]
                self.assertEqual(
                    client.get(
                        "/api/v2/me/bookings",
                        params={"cursor": other_cursor},
                        headers={"Authorization": "Bearer other"},
                    ).status_code,
                    422,
                )
                self.assertEqual(
                    client.get(
                        "/api/v2/me/bookings",
                        params={"cursor": "not-valid"},
                        headers={"Authorization": "Bearer customer"},
                    ).status_code,
                    422,
                )
        finally:
            engine.dispose()

    def test_51(self):
        self.exercise(51)

    def test_100(self):
        self.exercise(100)

    def test_1000(self):
        self.exercise(1000)
