"""API vertical-slice integration tests against the isolated PostgreSQL server."""

import os
import unittest
from datetime import datetime, UTC, date
from fastapi.testclient import TestClient
from backend.booking_core.api import create_app
from backend.booking_core.audit_database import create_test_schema, test_engine
from backend.booking_core.service import BookingCore, ident
from backend.booking_core import schema as m

NOW = datetime(2027, 1, 1, 0, tzinfo=UTC)
DAY = date(2027, 1, 2)


class DisabledAPITest(unittest.TestCase):
    def test_feature_flag_default_off(self):
        app = create_app(None, lambda _: None, lambda: NOW)
        with TestClient(app) as c:
            self.assertEqual(c.get("/api/v2/organizations").status_code, 404)


@unittest.skipUnless(
    os.getenv("BOOKING_CORE_TESTS") == "1", "explicit PG core tests disabled"
)
class BookingCoreAPITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.schema = create_test_schema()
        cls.core = BookingCore(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        with self.engine.begin() as c:
            self.owner, self.customer, self.master, self.other = [
                ident(c, m.profiles, display_name=x)
                for x in ("Owner", "Customer", "Master", "Other")
            ]
        self.credentials = {
            "owner": self.owner,
            "customer": self.customer,
            "master": self.master,
            "other": self.other,
        }
        self.app = create_app(
            self.core,
            self.credentials.get,
            lambda: NOW,
            enabled=True,
            accepted_staff_link=lambda actor, org, proof: (
                self.master
                if actor == self.owner and proof == "synthetic-proof"
                else None
            ),
        )
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def call(self, method, path, who="owner", json=None, code=200):
        response = self.client.request(
            method,
            "/api/v2/" + path,
            headers={"Authorization": "Bearer " + who},
            json=json,
        )
        self.assertEqual(response.status_code, code, response.text)
        if response.content:
            return response.json()

    def setup_catalog(self):
        org = self.call(
            "POST",
            "organizations",
            json={"name": "Synthetic Barbershop", "timezone": "Europe/Moscow"},
            code=201,
        )["id"]
        base = f"organizations/{org}"
        staff = self.call(
            "POST",
            base + "/staff",
            json={"name": "Synthetic Master", "accepted_link": "synthetic-proof"},
            code=201,
        )["id"]
        member = self.call(
            "POST",
            f"{base}/staff/{staff}/grant-own-schedule",
            json={"profile_id": self.master},
            code=201,
        )["id"]
        service = self.call(
            "POST",
            base + "/services",
            json={"name": "Стрижка", "duration_minutes": 60, "price_kopecks": 250000},
            code=201,
        )["id"]
        self.call("PUT", f"{base}/staff/{staff}/services", json={"service_id": service})
        schedule = f"{base}/staff/{staff}/schedule"
        v = self.call("GET", schedule)["version"]
        self.call(
            "PUT",
            schedule,
            json={
                "version": v,
                "intervals": [{"weekday": 6, "start_minute": 540, "end_minute": 1080}],
            },
        )
        return org, staff, service, member

    def test_complete_vertical_slice_and_restart(self):
        org, staff, service, member = self.setup_catalog()
        base = f"organizations/{org}"
        self.assertIn(
            org,
            [x["id"] for x in self.call("GET", "organizations", "customer")["items"]],
        )
        self.assertFalse(
            self.call("GET", "organizations", "customer")["items"][-1]["is_owner"]
        )
        catalog = self.call("GET", base + "/catalog", "customer")
        self.assertEqual(
            catalog["assignments"], [{"staff_id": staff, "service_id": service}]
        )
        available = (
            f"{base}/availability?staff_id={staff}&service_id={service}&day=2027-01-02"
        )
        proposal = self.call("GET", available, "customer")
        slots = proposal["starts"]
        self.assertEqual(len(slots), 33)
        start = slots[0]
        new = slots[8]
        payload = {
            "staff_id": staff,
            "service_id": service,
            "starts_at": start,
            "client_name": "Synthetic customer",
            "operation_id": "create-1",
            "offer_token": proposal["offer"]["token"],
        }
        b = self.call("POST", base + "/bookings", "customer", payload, 201)
        self.assertNotIn(start, self.call("GET", available, "customer")["starts"])
        self.assertEqual(
            self.call("POST", base + "/bookings", "customer", payload, 200)["id"],
            b["id"],
        )
        self.assertEqual(
            self.call("GET", base + "/calendar", "owner")["items"][0]["id"], b["id"]
        )
        busy = self.call("GET", base + "/calendar", "master")["items"][0]
        self.assertEqual(busy["label"], "Занято")
        self.assertNotIn("client_name", busy)
        self.assertNotIn("service_id", busy)
        self.assertEqual(
            self.call("GET", "me/bookings", "customer")["items"][0]["id"], b["id"]
        )
        card = self.call("GET", base + "/clients", "owner")["items"][0]
        self.assertEqual(card["display_name"], "Synthetic customer")
        self.call("GET", base + "/clients", "master", code=403)
        self.call("GET", base + "/calendar", "other", code=403)
        booking = f"{base}/bookings/{b['id']}"
        self.call(
            "POST",
            booking + "/reschedule",
            "customer",
            {"version": 1, "starts_at": new, "operation_id": "move-1"},
        )
        slots_after = self.call("GET", available, "customer")["starts"]
        self.assertIn(start, slots_after)
        self.assertNotIn(new, slots_after)
        self.call(
            "POST",
            booking + "/cancel",
            "customer",
            {"version": 2, "operation_id": "cancel-1"},
        )
        self.assertIn(new, self.call("GET", available, "customer")["starts"])
        self.assertEqual(
            [x["kind"] for x in self.call("GET", booking + "/history", "customer")],
            ["created", "rescheduled", "cancelled"],
        )
        self.call(
            "POST",
            f"{base}/staff/{staff}/revoke-access",
            json={"profile_id": self.master, "member_id": member},
        )
        self.call("GET", base + "/calendar", "master", code=403)
        another = test_engine(self.schema)
        try:
            restarted = create_app(
                BookingCore(another), self.credentials.get, lambda: NOW, enabled=True
            )
            with TestClient(restarted) as client:
                rs = client.get(
                    "/api/v2/me/bookings?view=history",
                    headers={"Authorization": "Bearer customer"},
                )
                self.assertEqual(rs.status_code, 200)
                self.assertEqual(rs.json()["items"][0]["version"], 3)
                self.assertEqual(rs.json()["items"][0]["status"], "cancelled")
        finally:
            another.dispose()

    def test_auth_validation_and_stale_schedule(self):
        org, staff, service, _ = self.setup_catalog()
        base = f"organizations/{org}"
        self.assertEqual(self.client.get("/api/v2/organizations").status_code, 401)
        self.call("GET", "organizations", "bad", code=401)
        self.call(
            "POST",
            base + "/services",
            "customer",
            {"name": "Forged", "duration_minutes": 60, "price_kopecks": 0},
            403,
        )
        self.call(
            "POST",
            base + "/staff",
            json={"name": "Invalid", "profile_id": self.other},
            code=422,
        )
        self.call(
            "POST",
            base + "/staff",
            json={"name": "Invalid", "accepted_link": "fake"},
            code=403,
        )
        payload = {
            "staff_id": staff,
            "service_id": service,
            "starts_at": "2027-01-02T06:00:00Z",
            "client_name": "Synthetic",
            "operation_id": "create",
            "client_profile_id": self.other,
            "offer_token": self.core.offer_for(self.customer, org, staff, service)[
                "token"
            ],
        }
        self.call("POST", base + "/bookings", "customer", payload, 422)
        payload.pop("client_profile_id")
        for timestamp in ("2027-01-02T06:00:00", 1798869600):
            self.call(
                "POST",
                base + "/bookings",
                "customer",
                {**payload, "starts_at": timestamp},
                422,
            )
        schedule = f"{base}/staff/{staff}/schedule"
        current = self.call("GET", schedule)["version"]
        self.call("PUT", schedule, json={"version": 0, "intervals": []}, code=409)
        self.assertEqual(self.call("GET", schedule)["version"], current)
        self.call("POST", base + "/bookings", "customer", payload, 201)
        error = self.call(
            "POST",
            base + "/bookings",
            "other",
            {
                **payload,
                "operation_id": "other",
                "offer_token": self.core.offer_for(self.other, org, staff, service)[
                    "token"
                ],
            },
            409,
        )
        self.assertEqual(error, {"error": "overlap"})
        self.call("GET", base + "/calendar?staff_id=999999", "master", code=403)

    def test_offer_changed_and_replay_preserves_snapshot(self):
        org, staff, service, _ = self.setup_catalog()
        base = f"organizations/{org}"
        url = (
            f"{base}/availability?staff_id={staff}&service_id={service}&day=2027-01-02"
        )
        result = self.call("GET", url, "customer")
        offer = result["offer"]
        self.assertEqual(
            (offer["price_kopecks"], offer["duration_minutes"]), ("250000", 60)
        )
        payload = {
            "staff_id": staff,
            "service_id": service,
            "starts_at": result["starts"][0],
            "client_name": "Synthetic",
            "operation_id": "original",
            "offer_token": offer["token"],
        }
        self.call(
            "POST", base + "/bookings", "customer", {**payload, "price_kopecks": 1}, 422
        )
        self.call(
            "POST",
            base + "/bookings",
            "customer",
            {**payload, "duration_minutes": 1},
            422,
        )
        missing = dict(payload)
        missing.pop("offer_token")
        self.call("POST", base + "/bookings", "customer", missing, 422)
        created = self.call("POST", base + "/bookings", "customer", payload, 201)
        stale = {**payload, "operation_id": "second", "starts_at": result["starts"][8]}
        self.call(
            "PUT",
            f"{base}/services/{service}",
            json={
                "name": "Стрижка",
                "duration_minutes": 90,
                "price_kopecks": 310000,
                "is_active": True,
            },
        )
        error = self.call("POST", base + "/bookings", "customer", stale, 409)
        self.assertEqual(error["error"], "offer_changed")
        revised = error["offer"]
        self.assertEqual(
            (revised["price_kopecks"], revised["duration_minutes"]), ("310000", 90)
        )
        self.assertNotEqual(revised["token"], offer["token"])
        self.assertEqual(len(self.call("GET", "me/bookings", "customer")["items"]), 1)
        replay = self.call("POST", base + "/bookings", "customer", payload, 200)
        self.assertEqual(
            (
                replay["id"],
                replay["service_price_kopecks"],
                replay["service_duration_minutes"],
            ),
            (created["id"], 250000, 60),
        )
        accepted = self.call(
            "POST",
            base + "/bookings",
            "customer",
            {**stale, "offer_token": revised["token"]},
            201,
        )
        self.assertEqual(
            (accepted["service_price_kopecks"], accepted["service_duration_minutes"]),
            (310000, 90),
        )
        self.call("PATCH", base + "/activity", json={"is_active": False})
        replay = self.call("POST", base + "/bookings", "customer", payload, 200)
        self.assertEqual(replay["id"], created["id"])

    def test_offer_unavailable_and_catalog_changes(self):
        org, staff, service, _ = self.setup_catalog()
        base = f"organizations/{org}"
        url = (
            f"{base}/availability?staff_id={staff}&service_id={service}&day=2027-01-02"
        )
        result = self.call("GET", url, "customer")
        payload = {
            "staff_id": staff,
            "service_id": service,
            "starts_at": result["starts"][0],
            "client_name": "Synthetic",
            "operation_id": "original",
            "offer_token": result["offer"]["token"],
        }
        self.call(
            "PUT", f"{base}/staff/{staff}", json={"name": "Renamed", "is_active": True}
        )
        self.assertEqual(
            self.call("POST", base + "/bookings", "customer", payload, 409)["error"],
            "offer_changed",
        )
        current = self.call("GET", url, "customer")["offer"]
        self.assertEqual(current["staff_name"], "Renamed")
        payload["offer_token"] = current["token"]
        for endpoint, disabled, enabled in (
            (
                f"{base}/staff/{staff}/services",
                {"service_id": service, "is_active": False},
                {"service_id": service, "is_active": True},
            ),
            (
                f"{base}/services/{service}",
                {
                    "name": "Стрижка",
                    "duration_minutes": 60,
                    "price_kopecks": 250000,
                    "is_active": False,
                },
                {
                    "name": "Стрижка",
                    "duration_minutes": 60,
                    "price_kopecks": 250000,
                    "is_active": True,
                },
            ),
            (
                f"{base}/staff/{staff}",
                {"name": "Renamed", "is_active": False},
                {"name": "Renamed", "is_active": True},
            ),
        ):
            self.call("PUT", endpoint, json=disabled)
            self.assertEqual(
                self.call("POST", base + "/bookings", "customer", payload, 409)[
                    "error"
                ],
                "offer_unavailable",
            )
            self.call("PUT", endpoint, json=enabled)
            error = self.call("POST", base + "/bookings", "customer", payload, 409)
            self.assertEqual(error["error"], "offer_changed")
            payload["offer_token"] = error["offer"]["token"]
        self.call("PATCH", base + "/activity", json={"is_active": False})
        self.assertEqual(
            self.call("POST", base + "/bookings", "customer", payload, 409)["error"],
            "offer_unavailable",
        )
        self.call("PATCH", base + "/activity", json={"is_active": True})
        error = self.call("POST", base + "/bookings", "customer", payload, 409)
        self.assertEqual(error["error"], "offer_changed")
        self.assertEqual(self.call("GET", "me/bookings", "customer")["items"], [])
        self.call(
            "POST",
            base + "/bookings",
            "other",
            {**payload, "offer_token": error["offer"]["token"]},
            409,
        )

    def test_timezone_change_invalidates_offer_even_without_workday(self):
        org, staff, service, _ = self.setup_catalog()
        base = f"organizations/{org}"
        schedule = f"{base}/staff/{staff}/schedule"
        v = self.call("GET", schedule)["version"]
        self.call("PUT", schedule, json={"version": v, "intervals": []})
        proposal = self.call(
            "GET",
            f"{base}/availability?staff_id={staff}&service_id={service}&day=2027-01-02",
            "customer",
        )
        self.assertEqual(proposal["starts"], [])
        self.call("PATCH", base + "/timezone", json={"timezone": "UTC"})
        payload = {
            "staff_id": staff,
            "service_id": service,
            "starts_at": "2027-01-02T09:00:00Z",
            "client_name": "Synthetic",
            "operation_id": "timezone",
            "offer_token": proposal["offer"]["token"],
        }
        changed = self.call("POST", base + "/bookings", "customer", payload, 409)
        self.assertEqual(changed["error"], "offer_changed")
        self.assertEqual(changed["offer"]["timezone"], "UTC")

    def test_move_options_use_original_snapshot_and_current_access(self):
        org, staff, service, _ = self.setup_catalog()
        base = f"organizations/{org}"
        url = (
            f"{base}/availability?staff_id={staff}&service_id={service}&day=2027-01-02"
        )
        result = self.call("GET", url, "customer")
        payload = {
            "staff_id": staff,
            "service_id": service,
            "starts_at": result["starts"][0],
            "client_name": "Synthetic",
            "operation_id": "original",
            "offer_token": result["offer"]["token"],
        }
        booking = self.call("POST", base + "/bookings", "customer", payload, 201)
        self.call(
            "PUT",
            f"{base}/services/{service}",
            json={
                "name": "New",
                "duration_minutes": 120,
                "price_kopecks": 999999,
                "is_active": True,
            },
        )
        options = f"{base}/bookings/{booking['id']}/reschedule-options?day=2027-01-02&version=1"
        moves = self.call("GET", options, "customer")
        self.assertEqual(
            (moves["duration_minutes"], moves["price_kopecks"]), (60, "250000")
        )
        self.assertIn(payload["starts_at"], moves["starts"])
        self.assertGreater(
            len(moves["starts"]), len(self.call("GET", url, "customer")["starts"])
        )
        self.call("GET", options, "other", code=404)
        moved = self.call(
            "POST",
            f"{base}/bookings/{booking['id']}/reschedule",
            "customer",
            {"version": 1, "starts_at": moves["starts"][-1], "operation_id": "move"},
            200,
        )
        self.assertEqual(
            (moved["service_duration_minutes"], moved["service_price_kopecks"]),
            (60, 250000),
        )
        self.call("GET", options, "customer", code=409)

    def test_profile_and_owner_rights_rechecked_after_selection(self):
        from sqlalchemy import update

        org, staff, service, _ = self.setup_catalog()
        base = f"organizations/{org}"
        result = self.call(
            "GET",
            f"{base}/availability?staff_id={staff}&service_id={service}&day=2027-01-02",
            "customer",
        )
        payload = {
            "staff_id": staff,
            "service_id": service,
            "starts_at": result["starts"][0],
            "client_name": "Synthetic",
            "operation_id": "create",
            "offer_token": result["offer"]["token"],
        }
        with self.engine.begin() as c:
            c.execute(
                update(m.profiles)
                .where(m.profiles.c.id == self.customer)
                .values(is_active=False)
            )
        self.call("POST", base + "/bookings", "customer", payload, 401)
        schedule = f"{base}/staff/{staff}/schedule"
        v = self.call("GET", schedule)["version"]
        with self.engine.begin() as c:
            c.execute(
                update(m.owners)
                .where(
                    m.owners.c.organization_id == org,
                    m.owners.c.profile_id == self.owner,
                )
                .values(is_active=False)
            )
        self.call("PUT", schedule, json={"version": v, "intervals": []}, code=403)
        with self.engine.begin() as c:
            c.execute(
                update(m.owners)
                .where(
                    m.owners.c.organization_id == org,
                    m.owners.c.profile_id == self.owner,
                )
                .values(is_active=True)
            )
        self.assertEqual(self.call("GET", schedule)["version"], v)
