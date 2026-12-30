"""Owner-only staff access, tuple validation and concurrency on real PostgreSQL."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, UTC
from sqlalchemy import insert, select, update
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.booking_core import schema as m
from backend.booking_core.api import create_app
from backend.booking_core.audit_database import create_test_schema
from backend.booking_core.service import BookingCore, ident

NOW = datetime(2027, 1, 1, tzinfo=UTC)


@unittest.skipUnless(
    os.getenv("BOOKING_CORE_TESTS") == "1", "explicit PG core tests disabled"
)
class StaffAccessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.schema = create_test_schema()
        cls.core = BookingCore(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        with self.engine.begin() as c:
            self.ids = {
                r: ident(c, m.profiles, display_name=r)
                for r in ("owner", "other_owner", "client", "alpha", "beta", "gamma")
            }
        self.owner = self.ids["owner"]
        self.a = self.core.create_organization(self.owner, "A", "UTC", NOW)
        self.b = self.core.create_organization(self.ids["other_owner"], "B", "UTC", NOW)
        self.staff = {
            r: self.core.create_staff(self.owner, self.a, r, NOW, self.ids[r])
            for r in ("alpha", "beta", "gamma")
        }
        self.foreign_staff = self.core.create_staff(
            self.ids["other_owner"], self.b, "Beta B", NOW, self.ids["beta"]
        )
        self.members = {
            r: self.core.grant_own_schedule(self.owner, self.a, self.staff[r], NOW)
            for r in ("alpha", "beta")
        }
        self.foreign_member = self.core.grant_own_schedule(
            self.ids["other_owner"], self.b, self.foreign_staff, NOW
        )
        self.app = create_app(self.core, self.ids.get, lambda: NOW, enabled=True)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def path(self, role, suffix="access"):
        return f"/api/v2/organizations/{self.a}/staff/{self.staff[role]}/{suffix}"

    def call(self, method, path, *, who="owner", body=None, code=200, client=None):
        response = (client or self.client).request(
            method, path, headers={"Authorization": "Bearer " + who}, json=body
        )
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def payload(self, role):
        return {"profile_id": self.ids[role], "member_id": self.members[role]}

    def state(self):
        with self.engine.connect() as c:
            return dict(
                c.execute(
                    select(m.employees.c.id, m.employees.c.is_active).where(
                        m.employees.c.id.in_(
                            [*self.members.values(), self.foreign_member]
                        )
                    )
                ).all()
            )

    def audit(self):
        with self.engine.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    select(m.audit)
                    .where(
                        m.audit.c.organization_id == self.a,
                        m.audit.c.action == "membership.revoked",
                    )
                    .order_by(m.audit.c.id)
                ).mappings()
            ]

    def test_owner_gets_exact_link_and_current_membership(self):
        for r in ("alpha", "beta"):
            data = self.call("GET", self.path(r))
            self.assertEqual(
                data,
                {
                    "organization_id": self.a,
                    "staff_id": self.staff[r],
                    "staff_name": r,
                    **self.payload(r),
                    "status": "active",
                    "can_grant": False,
                    "can_revoke": True,
                },
            )
        gamma = self.call("GET", self.path("gamma"))
        self.assertEqual(gamma["status"], "not_granted")
        self.assertTrue(gamma["can_grant"])
        self.assertIsNone(gamma["member_id"])

    def test_membership_private_and_catalog_does_not_expose_link(self):
        for who in ("client", "alpha", "beta", "other_owner"):
            for r in ("alpha", "beta"):
                self.assertEqual(
                    self.call("GET", self.path(r), who=who, code=403),
                    {"error": "forbidden"},
                )
            catalog = self.call(
                "GET", f"/api/v2/organizations/{self.a}/catalog", who=who
            )
            for person in catalog["staff"]:
                self.assertFalse(
                    {"profile_id", "member_id", "position_id", "can_revoke"}
                    & person.keys()
                )
        self.call("GET", self.path("alpha"), who="unknown", code=401)

    def test_wrong_tuple_and_legacy_route_cannot_revoke(self):
        before = self.state()
        for data in (
            self.payload("alpha"),
            {"profile_id": self.ids["beta"], "member_id": self.members["alpha"]},
            {"profile_id": self.ids["alpha"], "member_id": self.members["beta"]},
            {"profile_id": self.ids["beta"], "member_id": self.foreign_member},
        ):
            self.call("POST", self.path("beta", "revoke-access"), body=data, code=409)
        self.call(
            "POST",
            f"/api/v2/organizations/{self.a}/staff/{self.foreign_staff}/revoke-access",
            body=self.payload("beta"),
            code=404,
        )
        self.call(
            "POST",
            f"/api/v2/organizations/{self.a}/members/{self.members['alpha']}/revoke",
            code=404,
        )
        for data in (
            None,
            {"member_id": self.members["beta"]},
            {"profile_id": True, "member_id": self.members["beta"]},
        ):
            self.call("POST", self.path("beta", "revoke-access"), body=data, code=422)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.audit())

    def test_revoke_is_exact_and_repeat_audited_once(self):
        before = self.state()
        for _ in range(2):
            self.call(
                "POST", self.path("beta", "revoke-access"), body=self.payload("beta")
            )
        before[self.members["beta"]] = False
        self.assertEqual(self.state(), before)
        self.assertEqual(self.call("GET", self.path("beta"))["status"], "revoked")
        self.assertFalse(self.call("GET", self.path("beta"))["can_grant"])
        self.call(
            "POST",
            self.path("beta", "grant-own-schedule"),
            body={"profile_id": self.ids["beta"]},
            code=409,
        )
        (event,) = self.audit()
        self.assertEqual(event["actor_profile_id"], self.owner)
        self.assertEqual(event["object_id"], self.members["beta"])
        self.assertEqual(
            event["safe_values"],
            {"staff_id": self.staff["beta"], "profile_id": self.ids["beta"]},
        )
        self.assertEqual(event["created_at"], NOW)
        # Shared profile independently remains employed by B.
        self.assertTrue(self.state()[self.foreign_member])

    def test_no_permission_to_revoke_or_grant_even_with_valid_tuple(self):
        before = self.state()
        for who in ("client", "alpha", "beta", "other_owner"):
            self.call(
                "POST",
                self.path("beta", "revoke-access"),
                who=who,
                body=self.payload("beta"),
                code=403,
            )
            self.call(
                "POST",
                self.path("gamma", "grant-own-schedule"),
                who=who,
                body={"profile_id": self.ids["gamma"]},
                code=403,
            )
        self.assertEqual(self.state(), before)
        self.assertFalse(self.audit())

    def test_owner_rights_lost_between_read_and_write(self):
        self.call("GET", self.path("beta"))
        with self.engine.begin() as c:
            c.execute(
                update(m.owners)
                .where(
                    m.owners.c.organization_id == self.a,
                    m.owners.c.profile_id == self.owner,
                )
                .values(is_active=False)
            )
        self.call(
            "POST",
            self.path("beta", "revoke-access"),
            body=self.payload("beta"),
            code=403,
        )
        self.call("GET", self.path("beta"), code=403)
        self.assertTrue(self.state()[self.members["beta"]])
        self.assertFalse(self.audit())

    def test_grant_requires_current_link_and_never_restores_revoked(self):
        self.call(
            "POST",
            self.path("gamma", "grant-own-schedule"),
            body={"profile_id": self.ids["alpha"]},
            code=409,
        )
        self.call("POST", self.path("gamma", "grant-own-schedule"), code=422)
        member = self.call(
            "POST",
            self.path("gamma", "grant-own-schedule"),
            body={"profile_id": self.ids["gamma"]},
            code=201,
        )["id"]
        self.assertEqual(self.call("GET", self.path("gamma"))["member_id"], member)
        self.call(
            "POST",
            self.path("gamma", "grant-own-schedule"),
            body={"profile_id": self.ids["gamma"]},
            code=409,
        )

    def test_unlinked_or_inactive_profile_cannot_grant(self):
        unlinked = self.core.create_staff(self.owner, self.a, "Unlinked", NOW)
        url = f"/api/v2/organizations/{self.a}/staff/{unlinked}"
        self.assertEqual(self.call("GET", url + "/access")["status"], "unlinked")
        self.call(
            "POST",
            url + "/grant-own-schedule",
            body={"profile_id": self.ids["gamma"]},
            code=422,
        )
        with self.engine.begin() as c:
            c.execute(
                update(m.profiles)
                .where(m.profiles.c.id == self.ids["gamma"])
                .values(is_active=False)
            )
        data = self.call("GET", self.path("gamma"))
        self.assertEqual(data["status"], "unavailable")
        self.assertFalse(data["can_grant"])
        self.call(
            "POST",
            self.path("gamma", "grant-own-schedule"),
            body={"profile_id": self.ids["gamma"]},
            code=409,
        )

    def test_deactivation_cannot_restore_revoked_membership(self):
        self.core.edit_staff(self.owner, self.a, self.staff["beta"], "Beta", False, NOW)
        result = self.call("GET", self.path("beta"))
        self.assertEqual(result["status"], "revoked")
        self.core.edit_staff(self.owner, self.a, self.staff["beta"], "Beta", True, NOW)
        self.assertEqual(self.call("GET", self.path("beta"))["status"], "revoked")
        self.call(
            "POST",
            self.path("beta", "grant-own-schedule"),
            body={"profile_id": self.ids["beta"]},
            code=409,
        )

    def test_stale_link_rejected_after_synthetic_rebinding(self):
        # There is no rebind endpoint in this slice. Simulate future adapter
        # changing the staff link; old owner confirmation must not revoke Alpha.
        old = self.call("GET", self.path("beta"))
        with self.engine.begin() as c:
            c.execute(
                update(m.staff)
                .where(m.staff.c.id == self.staff["beta"])
                .values(profile_id=None)
            )
        self.call(
            "POST",
            self.path("beta", "revoke-access"),
            body={"profile_id": old["profile_id"], "member_id": old["member_id"]},
            code=409,
        )
        self.assertTrue(self.state()[self.members["beta"]])
        self.assertFalse(self.audit())

    def test_concurrent_revoke_is_single_audit(self):
        barrier = Barrier(2)

        def revoke(_):
            with TestClient(self.app) as client:
                barrier.wait(timeout=10)
                return self.call(
                    "POST",
                    self.path("beta", "revoke-access"),
                    body=self.payload("beta"),
                    client=client,
                )

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(
                list(pool.map(revoke, range(2))), [{"ok": True}, {"ok": True}]
            )
        self.assertFalse(self.state()[self.members["beta"]])
        self.assertTrue(self.state()[self.members["alpha"]])
        self.assertEqual(len(self.audit()), 1)

    def test_concurrent_grant_only_one_membership(self):
        barrier = Barrier(2)

        def grant(_):
            with TestClient(self.app) as client:
                barrier.wait(timeout=10)
                r = client.post(
                    self.path("gamma", "grant-own-schedule"),
                    headers={"Authorization": "Bearer owner"},
                    json={"profile_id": self.ids["gamma"]},
                )
                return r.status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(grant, range(2))), [201, 409])
        data = self.call("GET", self.path("gamma"))
        self.assertEqual(data["status"], "active")
        with self.engine.connect() as c:
            results = c.execute(
                select(m.audit.c.id).where(
                    m.audit.c.organization_id == self.a,
                    m.audit.c.action == "membership.granted",
                    m.audit.c.object_id == data["member_id"],
                )
            ).all()
        self.assertEqual(len(results), 1)

    def test_inactive_position_reports_unavailable_but_can_be_revoked(self):
        with self.engine.begin() as c:
            role = c.execute(
                select(m.employees.c.position_id).where(
                    m.employees.c.id == self.members["beta"]
                )
            ).scalar_one()
            c.execute(
                update(m.positions)
                .where(m.positions.c.id == role)
                .values(is_active=False)
            )
        data = self.call("GET", self.path("beta"))
        self.assertEqual(data["status"], "unavailable")
        self.assertTrue(data["can_revoke"])
        self.call("POST", self.path("beta", "revoke-access"), body=self.payload("beta"))
        self.assertFalse(self.state()[self.members["beta"]])

    def test_grant_cannot_inherit_broader_existing_position(self):
        with self.engine.begin() as c:
            role = c.execute(
                select(m.employees.c.position_id).where(
                    m.employees.c.id == self.members["alpha"]
                )
            ).scalar_one()
            c.execute(
                insert(m.permissions).values(
                    organization_id=self.a, position_id=role, permission="clients.view"
                )
            )
        self.call(
            "POST",
            self.path("gamma", "grant-own-schedule"),
            body={"profile_id": self.ids["gamma"]},
            code=409,
        )
        self.assertIsNone(self.call("GET", self.path("gamma"))["member_id"])

    def test_audit_failure_rolls_back_revoke(self):
        before = self.state()
        with patch.object(
            self.core, "_audit", side_effect=RuntimeError("synthetic audit failure")
        ):
            with self.assertRaises(RuntimeError):
                self.core.revoke_access(
                    self.owner,
                    self.a,
                    self.staff["beta"],
                    self.ids["beta"],
                    self.members["beta"],
                    NOW,
                )
        self.assertEqual(self.state(), before)
        self.assertFalse(self.audit())

    def test_concurrent_grant_and_revoke_distinct_staff(self):
        barrier = Barrier(2)

        def grant():
            barrier.wait(timeout=10)
            return self.core.grant_own_schedule(
                self.owner,
                self.a,
                self.staff["gamma"],
                NOW,
                expected_profile_id=self.ids["gamma"],
            )

        def revoke():
            barrier.wait(timeout=10)
            self.core.revoke_access(
                self.owner,
                self.a,
                self.staff["beta"],
                self.ids["beta"],
                self.members["beta"],
                NOW,
            )

        with ThreadPoolExecutor(2) as pool:
            g, r = pool.submit(grant), pool.submit(revoke)
            member = g.result(timeout=15)
            r.result(timeout=15)
        self.assertEqual(self.call("GET", self.path("gamma"))["member_id"], member)
        self.assertEqual(self.call("GET", self.path("beta"))["status"], "revoked")
        self.assertTrue(self.state()[self.members["alpha"]])
        self.assertTrue(self.state()[self.foreign_member])
        self.assertEqual(len(self.audit()), 1)
